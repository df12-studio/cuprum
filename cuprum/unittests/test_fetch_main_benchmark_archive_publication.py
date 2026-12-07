"""Regression tests for benchmark artefact publication."""

from __future__ import annotations

import typing as typ

import pytest

from benchmarks._artefact_archive import extract_artefact_archive
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import (
    published_names,
)
from cuprum.unittests._artefact_archive_support import (
    zip_bytes as _zip_bytes,
)

if typ.TYPE_CHECKING:
    import pathlib as pth


def test_extract_replaces_an_existing_destination_on_success(
    tmp_path: pth.Path,
) -> None:
    """A successful extraction replaces an existing baseline file."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "main-plan.json"
    existing.write_text('{"old": true}', encoding="utf-8")

    extracted = extract_artefact_archive(
        archive_bytes=_zip_bytes({"main-plan.json": b'{"new": true}'}),
        output_dir=output_dir,
        limits=_limits(),
    )

    assert [path.name for path in extracted] == ["main-plan.json"], (
        "extraction should report the published destination"
    )
    assert existing.read_text(encoding="utf-8") == '{"new": true}', (
        "the staged file should replace the existing destination"
    )
    assert published_names(output_dir) == ["main-plan.json"], (
        "the staging directory must be removed after success"
    )


def test_extract_preserves_existing_files_when_a_later_member_fails(
    tmp_path: pth.Path,
) -> None:
    """A rejected archive publishes nothing and removes its staging."""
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
    assert published_names(output_dir) == ["main-plan.json"], (
        "the staging directory must be removed after failure"
    )


def test_extract_accepts_a_root_directory_record(tmp_path: pth.Path) -> None:
    """A root directory record does not reject an otherwise valid archive."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    extracted = extract_artefact_archive(
        archive_bytes=_zip_bytes({"./": b"", "baseline.json": b"{}"}),
        output_dir=output_dir,
        limits=_limits(),
    )

    assert [path.name for path in extracted] == ["baseline.json"], (
        "the file member should still be published"
    )
    assert published_names(output_dir) == ["baseline.json"], (
        "the directory record must not create a payload"
    )


def test_extract_rejects_escaping_directory_members(tmp_path: pth.Path) -> None:
    """A directory member that escapes the output directory is rejected."""
    with pytest.raises(ValueError, match="escapes output directory"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"../outside/": b""}),
            output_dir=tmp_path / "output",
            limits=_limits(),
        )
