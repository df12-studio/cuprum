"""Regression tests for benchmark artefact publication.

Publication must move validated members to their destinations without letting
another writer redirect the write through a swapped ancestor, and must refuse
a destination that is no longer a regular file.
"""

from __future__ import annotations

import os
import socket
import stat
import typing as typ
from contextlib import contextmanager

import pytest

import benchmarks._archive_publication as publication
from benchmarks._archive_publication import _open_output_root as _real_open_output_root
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
    import collections.abc as cabc
    import pathlib as pth

_POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="descriptor anchoring and symlink swaps are POSIX-only",
)
_ANCHORED_ONLY = pytest.mark.skipif(
    not publication._ANCHORED_OPERATIONS_AVAILABLE,
    reason="anchored directory operations are unavailable",
)
_ANCHORED_CASES = pytest.mark.parametrize(
    "anchored",
    [
        pytest.param(True, id="anchored"),
        pytest.param(False, id="fallback"),
    ],
)


def _force_mode(
    monkeypatch: pytest.MonkeyPatch,
    *,
    anchored: bool,
) -> None:
    """Force publication down the anchored or path-checked route."""
    if anchored and not publication._ANCHORED_OPERATIONS_AVAILABLE:
        pytest.skip("anchored directory operations are unavailable")
    monkeypatch.setattr(
        publication,
        "_ANCHORED_OPERATIONS_AVAILABLE",
        anchored,
    )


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


def test_extract_rejects_an_existing_directory_destination(
    tmp_path: pth.Path,
) -> None:
    """An existing directory at a destination is never replaced."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    destination = output_dir / "baseline.json"
    destination.mkdir()

    with pytest.raises(ValueError, match="not a regular file"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"baseline.json": b"{}"}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert destination.is_dir(), "the foreign directory must be preserved"
    assert published_names(output_dir) == ["baseline.json"], (
        "staging must be removed without publishing the file"
    )


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX-only")
@_ANCHORED_CASES
def test_extract_rejects_a_fifo_destination(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
    anchored: bool,
) -> None:
    """A FIFO planted at a destination is rejected before replacement."""
    _force_mode(monkeypatch, anchored=anchored)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    fifo = output_dir / "baseline.json"
    os.mkfifo(fifo)

    with pytest.raises(ValueError, match="not a regular file"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"baseline.json": b"{}"}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert stat.S_ISFIFO(os.lstat(fifo).st_mode), (
        "the FIFO must be preserved rather than replaced or opened"
    )


@pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX"),
    reason="UNIX-domain sockets are unavailable",
)
@_ANCHORED_CASES
def test_extract_rejects_a_socket_destination(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
    anchored: bool,
) -> None:
    """A UNIX socket planted at a destination is rejected before replacement."""
    _force_mode(monkeypatch, anchored=anchored)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    destination = output_dir / "baseline.json"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(destination))
        with pytest.raises(ValueError, match="not a regular file"):
            extract_artefact_archive(
                archive_bytes=_zip_bytes({"baseline.json": b"{}"}),
                output_dir=output_dir,
                limits=_limits(),
            )
    finally:
        server.close()

    assert stat.S_ISSOCK(os.lstat(destination).st_mode), (
        "the socket must be preserved rather than replaced"
    )


@_POSIX_ONLY
@_ANCHORED_CASES
def test_extract_rejects_a_symlink_destination(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
    anchored: bool,
) -> None:
    """A symlink planted at a destination is rejected, not followed."""
    _force_mode(monkeypatch, anchored=anchored)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    target = tmp_path / "outside.json"
    target.write_text("keep", encoding="utf-8")
    link = output_dir / "baseline.json"
    link.symlink_to(target)

    with pytest.raises(ValueError, match="not a regular file"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"baseline.json": b"{}"}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert target.read_text(encoding="utf-8") == "keep", (
        "the symlink target must not be replaced through the link"
    )
    assert link.is_symlink(), "the foreign symlink must be preserved"


@_POSIX_ONLY
@_ANCHORED_ONLY
def test_extract_rejects_an_ancestor_swapped_after_opening_the_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A symlink swapped in during publication cannot redirect the write."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    @contextmanager
    def swap_after_open(output_root: pth.Path) -> cabc.Iterator[int]:
        """Open the root, then replace an ancestor with a symlink."""
        with _real_open_output_root(output_root) as descriptor:
            (output_root / "nested").symlink_to(outside)
            yield descriptor

    monkeypatch.setattr(
        publication,
        "_open_output_root",
        swap_after_open,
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


@_POSIX_ONLY
def test_fallback_rejects_a_symlink_ancestor_before_creating_directories(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """The path-checked route refuses an ancestor that already escapes."""
    _force_mode(monkeypatch, anchored=False)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (output_dir / "nested").symlink_to(outside)

    with pytest.raises(ValueError, match="escapes output directory"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"nested/child.json": b"{}"}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert not list(outside.iterdir()), (
        "a rejected ancestor must not receive a directory or file"
    )


@_POSIX_ONLY
def test_fallback_rechecks_containment_before_replacement(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A swap between directory creation and replacement is still caught."""
    _force_mode(monkeypatch, anchored=False)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    nested = output_dir / "nested"
    real_create = publication._create_parent_directory

    def swap_after_create(destination: pth.Path) -> None:
        """Create the parent, then swap it for a symlink to outside."""
        real_create(destination)
        if destination.parent == nested:
            nested.rmdir()
            nested.symlink_to(outside)

    monkeypatch.setattr(
        publication,
        "_create_parent_directory",
        swap_after_create,
    )

    with pytest.raises(ValueError, match="escapes output directory"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"nested/child.json": b"{}"}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert not list(outside.iterdir()), (
        "the recheck must stop the replacement after the swap"
    )


@_POSIX_ONLY
@_ANCHORED_ONLY
def test_anchored_publication_uses_directory_descriptors_on_both_sides(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """Replacement renames relative to verified source and destination fds."""
    output_dir = tmp_path / "output"
    observed: list[tuple[int | None, int | None]] = []
    real_rename = os.rename

    def recording_rename(
        source: str,
        destination: str,
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
    ) -> None:
        """Record the descriptors used for one rename, then perform it."""
        observed.append((src_dir_fd, dst_dir_fd))
        real_rename(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )

    monkeypatch.setattr(
        "benchmarks._archive_publication.os.rename",
        recording_rename,
    )

    extract_artefact_archive(
        archive_bytes=_zip_bytes({"nested/baseline.json": b"{}"}),
        output_dir=output_dir,
        limits=_limits(),
    )

    assert observed, "publication should rename one staged member"
    assert all(src is not None and dst is not None for src, dst in observed), (
        "both rename sides must be anchored to directory descriptors"
    )
