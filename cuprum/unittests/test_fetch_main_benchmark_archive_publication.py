"""Regression tests for benchmark artefact publication and rollback."""

from __future__ import annotations

import json
import os
import pathlib as pth
import shutil
import stat
import sys
import typing as typ

import pytest

from benchmarks._archive_publication import _file_signature as _real_file_signature
from benchmarks._artefact_archive import extract_artefact_archive
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import (
    zip_bytes as _zip_bytes,
)


def test_extract_preserves_an_existing_file_when_a_later_member_fails(
    tmp_path: pth.Path,
) -> None:
    """Nothing is published until every member has been staged successfully."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "main-plan.json"
    existing.write_text('{"keep": true}', encoding="utf-8")
    archive_bytes = _zip_bytes({
        "main-plan.json": b'{"replace": true}',
        "../escape.json": b'{"unsafe": true}',
    })

    with pytest.raises(ValueError, match="archive member path"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == '{"keep": true}', (
        "a failed later member must not replace the existing file"
    )
    assert [path.name for path in output_dir.iterdir()] == ["main-plan.json"], (
        "the staging directory must be removed after failure"
    )


def test_publication_failure_preserves_existing_file(tmp_path: pth.Path) -> None:
    """A directory destination is rejected before any file is published."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    (output_dir / "nested").mkdir()
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "nested": b"not-a-directory",
    })

    with pytest.raises(ValueError, match="destination is a directory"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == "keep", (
        "publication must not replace a file before all destinations are valid"
    )
    assert sorted(path.name for path in output_dir.iterdir()) == [
        "a.json",
        "nested",
    ], "staging must be removed and the existing entries preserved"


def test_staging_payloads_do_not_collide_with_backups(
    tmp_path: pth.Path,
) -> None:
    """An archive member named like a backup still publishes its payload."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("old", encoding="utf-8")
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        ".backup-0": b"archived",
    })

    extracted = extract_artefact_archive(
        archive_bytes=archive_bytes,
        output_dir=output_dir,
        limits=_limits(),
    )

    assert existing.read_text(encoding="utf-8") == '{"new": true}', (
        "the archive payload should replace the existing file"
    )
    assert (output_dir / ".backup-0").read_bytes() == b"archived", (
        "the archived payload must not be replaced by the backup copy"
    )
    assert [path.name for path in extracted] == ["a.json", ".backup-0"], (
        "extraction should report the published destinations in archive order"
    )


def test_existing_destination_is_preserved_without_copying(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """Backups hard-link the existing destination instead of copying it."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    archive_bytes = _zip_bytes({"a.json": b'{"new": true}'})
    linked: list[tuple[str, str]] = []
    real_link = os.link

    def record_link(
        source: os.PathLike[str] | str,
        target: os.PathLike[str] | str,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        """Record the hard link and delegate to the real implementation."""
        linked.append((str(source), str(target)))
        real_link(source, target, follow_symlinks=follow_symlinks)

    monkeypatch.setattr("benchmarks._archive_publication.os.link", record_link)

    extract_artefact_archive(
        archive_bytes=archive_bytes,
        output_dir=output_dir,
        limits=_limits(),
    )

    assert [source for source, _ in linked] == [str(existing)], (
        "the existing file should be preserved by a hard link"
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


def test_extract_replaces_an_existing_destination_on_success(
    tmp_path: pth.Path,
) -> None:
    """A successful extraction publishes over an existing destination."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "main-plan.json"
    existing.write_text('{"old": true}', encoding="utf-8")
    archive_bytes = _zip_bytes({"main-plan.json": b'{"new": true}'})

    extracted = extract_artefact_archive(
        archive_bytes=archive_bytes,
        output_dir=output_dir,
        limits=_limits(),
    )

    assert [path.name for path in extracted] == ["main-plan.json"], (
        "extraction should report the published destination"
    )
    assert existing.read_text(encoding="utf-8") == '{"new": true}', (
        "the staged file should replace the existing destination"
    )


def test_concurrent_publication_is_rejected(tmp_path: pth.Path) -> None:
    """An exclusive output lock rejects a second publisher."""
    fcntl = pytest.importorskip("fcntl")
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    directory_fd = os.open(output_dir, os.O_RDONLY)
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="another extraction is publishing"):
            extract_artefact_archive(
                archive_bytes=_zip_bytes({"a.json": b"{}"}),
                output_dir=output_dir,
                limits=_limits(),
            )
    finally:
        fcntl.flock(directory_fd, fcntl.LOCK_UN)
        os.close(directory_fd)

    assert not list(output_dir.iterdir()), "the rejected run must publish nothing"


def test_signature_failure_before_publish_preserves_existing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A staged-signature failure aborts before replacing the destination."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")

    def flaky_signature(path: pth.Path) -> tuple[int, int, int] | None:
        """Fail when inspecting the staged payload."""
        if path.parent.name == "payload":
            msg = "signature unavailable"
            raise OSError(msg)
        return _real_file_signature(path)

    monkeypatch.setattr(
        "benchmarks._archive_publication._file_signature",
        flaky_signature,
    )

    with pytest.raises(OSError, match="signature unavailable"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"a.json": b'{"new": true}'}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == "keep", (
        "a failed staged-signature lookup must leave the existing file untouched"
    )
    assert [path.name for path in output_dir.iterdir()] == ["a.json"], (
        "the staging directory must be removed"
    )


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
    reason="Windows chmod only toggles the read-only flag",
)
def test_refresh_preserves_existing_permissions(tmp_path: pth.Path) -> None:
    """A refreshed baseline keeps its restricted permission bits."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("old", encoding="utf-8")
    existing.chmod(0o600)

    extract_artefact_archive(
        archive_bytes=_zip_bytes({"a.json": b'{"new": true}'}),
        output_dir=output_dir,
        limits=_limits(),
    )

    assert stat.S_IMODE(existing.stat().st_mode) == 0o600, (
        "publication should preserve the existing destination's permissions"
    )


def test_publication_falls_back_to_copy_without_hard_links(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A filesystem without hard links still backs up existing files."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    copies: list[int] = []
    real_copy = shutil.copyfileobj

    def fail_link(*_args: object, **_kwargs: object) -> None:
        """Report that hard links are unsupported."""
        msg = "hard links unsupported"
        raise OSError(msg)

    def record_copy(
        source: typ.IO[bytes],
        sink: typ.IO[bytes],
        length: int = 0,
    ) -> None:
        """Record the chunk bound and delegate to the real copy."""
        copies.append(length)
        real_copy(source, sink, length)

    monkeypatch.setattr("benchmarks._archive_publication.os.link", fail_link)
    monkeypatch.setattr(
        "benchmarks._archive_publication.shutil.copyfileobj",
        record_copy,
    )

    extract_artefact_archive(
        archive_bytes=_zip_bytes({"a.json": b'{"new": true}'}),
        output_dir=output_dir,
        limits=_limits(),
    )

    assert copies == [64 * 1024], "the fallback should copy with a bounded 64 KiB chunk"
    assert existing.read_text(encoding="utf-8") == '{"new": true}', (
        "the copied backup should be removed after successful publication"
    )


def test_second_interrupt_retains_recovery_backups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """An interrupt during rollback keeps the staging backups."""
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
        """Fail the second publication."""
        if self.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        return real_replace(self, target)

    def interrupt_rollback(*_args: object, **_kwargs: object) -> list[OSError]:
        """Interrupt the rollback attempt."""
        raise KeyboardInterrupt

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
        "the backup must remain recoverable after a second interrupt"
    )
