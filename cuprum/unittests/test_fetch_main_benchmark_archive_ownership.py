"""Regression tests for benchmark artefact publication ownership.

These cases pin the rejection of a destination changed after preparation, the
preservation of foreign symlinks, the requirement for a backup when one was
expected, and the reporting of outputs left unresolved by an interrupted
rollback.
"""

from __future__ import annotations

import json
import shutil
import typing as typ

import pytest

from benchmarks._archive_publication import (
    RollbackIncompleteError,
    _PublishProgress,
)
from benchmarks._archive_publication import (
    _prepare_outputs as _real_prepare_outputs,
)
from benchmarks._archive_publication import (
    _replace_path as _real_replace_path,
)
from benchmarks._artefact_archive import extract_artefact_archive
from cuprum.unittests._artefact_archive_support import (
    _retained_backup,
    published_names,
)
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import (
    zip_bytes as _zip_bytes,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


def _single_staging_dir(output_dir: pth.Path) -> pth.Path:
    """Return the one retained staging directory."""
    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    return staging_dirs[0]


def test_destination_changed_after_preparation_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A destination changed after preparation aborts before replacement."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")

    def prepare_then_modify(
        outputs: cabc.Mapping[pth.Path, pth.Path],
        *,
        staging_dir: pth.Path,
        output_root: pth.Path,
        progress: _PublishProgress,
    ) -> None:
        """Prepare outputs, then let another writer change the destination."""
        _real_prepare_outputs(
            outputs,
            staging_dir=staging_dir,
            output_root=output_root,
            progress=progress,
        )
        existing.write_text("foreign", encoding="utf-8")

    monkeypatch.setattr(
        "benchmarks._archive_publication._prepare_outputs",
        prepare_then_modify,
    )

    with pytest.raises(ValueError, match="changed after preparation"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"a.json": b'{"new": true}'}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == "foreign", (
        "the foreign replacement must be preserved"
    )
    assert published_names(output_dir) == ["a.json"], (
        "prepared temporaries and backups must be removed"
    )


def test_symlink_replacement_retains_backup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A foreign symlink at the destination is not overwritten by rollback."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })

    def flaky_replace(source: pth.Path, destination: pth.Path) -> None:
        """Replace a.json with a foreign symlink, then fail b.json."""
        if destination.name == "b.json":
            foreign = output_dir / "foreign.json"
            foreign.write_text("foreign", encoding="utf-8")
            existing.unlink()
            existing.symlink_to(foreign)
            msg = "publication failed"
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

    assert existing.is_symlink(), "the foreign symlink must be preserved"
    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    backup, _ = _retained_backup(staging_dirs[0])
    assert backup.read_text(encoding="utf-8") == "keep", (
        "the backup must be retained when ownership cannot be established"
    )


def test_missing_backup_aborts_publication(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A destination that needed a backup cannot be replaced without one."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")

    def skip_backup(destination: pth.Path, *, progress: object) -> None:
        """Simulate the destination being absent when the backup was made."""
        del destination, progress

    monkeypatch.setattr(
        "benchmarks._archive_publication._prepare_backup",
        skip_backup,
    )

    with pytest.raises(ValueError, match="backup missing"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"a.json": b'{"new": true}'}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == "keep", (
        "the guarded destination must be left untouched"
    )
    assert published_names(output_dir) == ["a.json"], (
        "prepared temporaries must be removed"
    )


def test_interrupted_rollback_reports_pending_outputs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """An interrupted rollback names the outputs it did not resolve."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })

    def flaky_replace(source: pth.Path, destination: pth.Path) -> None:
        """Fail the second publication so rollback starts."""
        if destination.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        _real_replace_path(source, destination)

    def interrupt_rollback(*_args: object, **_kwargs: object) -> None:
        """Interrupt rollback before any destination is resolved."""
        raise KeyboardInterrupt

    monkeypatch.setattr(
        "benchmarks._archive_publication._replace_path",
        flaky_replace,
    )
    monkeypatch.setattr(
        "benchmarks._archive_publication._rollback_outputs",
        interrupt_rollback,
    )

    with pytest.raises(RollbackIncompleteError, match="unresolved:") as excinfo:
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    assert output_dir / "a.json" in excinfo.value.unresolved, (
        "the interrupted output must be named in the error"
    )
    staging = _single_staging_dir(output_dir)
    unresolved = json.loads(
        (staging / "backup" / "unresolved.json").read_text(encoding="utf-8")
    )
    assert set(unresolved["pending"]) == {
        str(output_dir / "a.json"),
        str(output_dir / "b.json"),
    }, "the pending outputs must be recorded in the manifest"

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"


def test_ancestor_symlink_swap_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A destination whose ancestor becomes a symlink is rejected."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    def prepare_then_swap(
        outputs: cabc.Mapping[pth.Path, pth.Path],
        *,
        staging_dir: pth.Path,
        output_root: pth.Path,
        progress: _PublishProgress,
    ) -> None:
        """Prepare outputs, then replace an ancestor with a symlink."""
        _real_prepare_outputs(
            outputs,
            staging_dir=staging_dir,
            output_root=output_root,
            progress=progress,
        )
        nested = output_root / "nested"
        shutil.rmtree(nested)
        nested.symlink_to(outside)

    monkeypatch.setattr(
        "benchmarks._archive_publication._prepare_outputs",
        prepare_then_swap,
    )

    with pytest.raises(ValueError, match="escapes output directory"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"nested/child.json": b"{}"}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert not list(outside.iterdir()), (
        "nothing may be written outside the output directory"
    )
