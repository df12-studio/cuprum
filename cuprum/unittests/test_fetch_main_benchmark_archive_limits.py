"""Regression tests for bounded benchmark artefact extraction.

The HTTP download cap bounds compressed bytes only. These tests pin the
expanded-size policy: declared and observed per-member limits, an aggregate
limit across members, a member-count limit, and cleanup of partial outputs.
"""

from __future__ import annotations

import dataclasses as dc
import json
import os
import pathlib as pth
import typing as typ
import zipfile

import pytest

from benchmarks._artefact_archive import ArchiveLimits, extract_artefact_archive
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import assert_extraction_rejected
from cuprum.unittests._artefact_archive_support import (
    zip_bytes as _zip_bytes,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def test_extract_rejects_member_declaring_more_than_member_budget(
    tmp_path: pth.Path,
) -> None:
    """A member whose declared expansion exceeds its ceiling is rejected."""
    assert_extraction_rejected(
        tmp_path,
        _zip_bytes({"baseline.json": b"a" * 4096}),
        limits=ArchiveLimits(
            max_member_bytes=1024,
            max_total_bytes=1 << 20,
            max_members=10,
        ),
        match="exceeding the limit of 1024",
    )


def test_extract_rejects_declared_total_above_archive_budget(
    tmp_path: pth.Path,
) -> None:
    """Members individually under budget are rejected once they sum over it."""
    assert_extraction_rejected(
        tmp_path,
        _zip_bytes({
            "first.json": b"a" * 800,
            "second.json": b"b" * 800,
        }),
        limits=ArchiveLimits(
            max_member_bytes=1024,
            max_total_bytes=1200,
            max_members=10,
        ),
        match="exceeding the limit of 1200",
    )


def test_extract_rejects_archive_with_too_many_members(
    tmp_path: pth.Path,
) -> None:
    """An archive declaring more entries than the ceiling is rejected."""
    archive_bytes = _zip_bytes({f"part-{index}.json": b"{}" for index in range(3)})

    with pytest.raises(ValueError, match="exceeding the limit of 2"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=tmp_path / "output",
            limits=ArchiveLimits(
                max_member_bytes=1024,
                max_total_bytes=1024,
                max_members=2,
            ),
        )


@dc.dataclass(frozen=True, slots=True)
class _PreflightRejection:
    """Describe an archive the preflight must reject before ZipFile."""

    archive_bytes: bytes
    limits: ArchiveLimits
    match: str
    error: type[Exception] = ValueError


def _assert_rejected_before_zip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
    *,
    case: _PreflightRejection,
) -> None:
    """Assert the preflight rejects the archive before ZipFile is built."""

    def fail_zip(*_args: object, **_kwargs: object) -> typ.NoReturn:
        """Fail if ZipFile is constructed before the preflight rejects."""
        msg = "the preflight rejection must precede ZipFile construction"
        raise AssertionError(msg)

    monkeypatch.setattr("benchmarks._artefact_archive.zipfile.ZipFile", fail_zip)
    with pytest.raises(case.error, match=case.match):
        extract_artefact_archive(
            archive_bytes=case.archive_bytes,
            output_dir=tmp_path / "output",
            limits=case.limits,
        )


def test_extract_rejects_excess_members_before_constructing_the_zip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """The entry-count ceiling applies before ZipFile allocates members."""
    _assert_rejected_before_zip(
        monkeypatch,
        tmp_path,
        case=_PreflightRejection(
            archive_bytes=_zip_bytes({
                f"part-{index}.json": b"{}" for index in range(3)
            }),
            limits=_limits(max_total_bytes=1024, max_members=2),
            match="exceeding the limit of 2",
        ),
    )


def _set_zip64_sentinels(archive_bytes: bytearray) -> None:
    """Set the conventional end-record directory fields to their sentinels."""
    eocd_offset = archive_bytes.rfind(b"PK\x05\x06")
    assert eocd_offset >= 0, "fixture should contain an end record"
    archive_bytes[eocd_offset + 16 : eocd_offset + 20] = b"\xff\xff\xff\xff"


def _set_zip64_locator(archive_bytes: bytearray) -> None:
    """Zero the conventional fields and place a ZIP64 locator before them."""
    eocd_offset = archive_bytes.rfind(b"PK\x05\x06")
    assert eocd_offset >= 20, "fixture should carry a trailing end record"
    archive_bytes[eocd_offset + 12 : eocd_offset + 20] = b"\x00" * 8
    archive_bytes[eocd_offset - 20 : eocd_offset - 16] = b"PK\x06\x07"


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(_set_zip64_sentinels, id="sentinel-fields"),
        pytest.param(_set_zip64_locator, id="locator-with-zero-fields"),
    ],
)
def test_extract_rejects_zip64_layouts_before_construction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
    mutate: cabc.Callable[[bytearray], None],
) -> None:
    """A ZIP64 layout is rejected before the reader parses it."""
    archive_bytes = bytearray(_zip_bytes({"baseline.json": b"{}"}))
    mutate(archive_bytes)

    _assert_rejected_before_zip(
        monkeypatch,
        tmp_path,
        case=_PreflightRejection(
            archive_bytes=bytes(archive_bytes),
            limits=_limits(),
            match="ZIP64 archives are not supported",
        ),
    )


def test_extract_rejects_ambiguous_end_records_before_construction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A later, inconsistent end record is rejected rather than skipped."""
    archive_bytes = _zip_bytes({"baseline.json": b"{}"}) + (
        b"PK\x05\x06" + b"\x00" * 18 + b"\xff\xff"
    )

    _assert_rejected_before_zip(
        monkeypatch,
        tmp_path,
        case=_PreflightRejection(
            archive_bytes=archive_bytes,
            limits=_limits(),
            match="ambiguous",
            error=zipfile.BadZipFile,
        ),
    )


def test_extract_rejects_structurally_invalid_zip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A structurally invalid archive raises the documented BadZipFile."""
    _assert_rejected_before_zip(
        monkeypatch,
        tmp_path,
        case=_PreflightRejection(
            archive_bytes=b"not a zip archive",
            limits=_limits(),
            match="end-of-central-directory",
            error=zipfile.BadZipFile,
        ),
    )


def test_extract_rejects_high_ratio_member_before_decompression(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A small archive expanding far beyond its budget fails on the declaration."""
    archive_bytes = _zip_bytes({"bomb.json": b"a" * (1024 * 1024)})
    assert len(archive_bytes) < 4096, "fixture should stay a small archive"

    def fail_stream(*_args: object, **_kwargs: object) -> typ.NoReturn:
        """Fail if extraction starts streaming before the size check."""
        msg = "declared-size rejection must precede streaming"
        raise AssertionError(msg)

    monkeypatch.setattr(
        "benchmarks._artefact_archive.stream_member_to_disk",
        fail_stream,
    )
    output_dir = tmp_path / "output"

    with pytest.raises(ValueError, match="exceeding the limit of 4096"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=ArchiveLimits(
                max_member_bytes=4096,
                max_total_bytes=1 << 20,
                max_members=10,
            ),
        )

    assert not list(output_dir.iterdir()), "no output should be written"


@pytest.mark.parametrize(
    "compression",
    [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA],
    ids=["bzip2", "lzma"],
)
def test_extract_rejects_compression_without_a_bounded_read(
    tmp_path: pth.Path,
    compression: int,
) -> None:
    """Methods that can decompress unbounded output are rejected up front."""
    assert_extraction_rejected(
        tmp_path,
        _zip_bytes(
            {"compressed.json": b"a" * 4096},
            compression=compression,
        ),
        limits=ArchiveLimits(
            max_member_bytes=1024 * 1024,
            max_total_bytes=1024 * 1024,
            max_members=10,
        ),
        match="unsupported compression method",
    )


def test_extract_removes_partial_outputs_after_a_write_failure(
    tmp_path: pth.Path,
) -> None:
    """A member colliding with an existing directory fails and cleans up."""
    archive_bytes = _zip_bytes({
        "nested/child.json": b'{"child": true}',
        "nested": b"not-a-directory",
    })
    output_dir = tmp_path / "output"

    with pytest.raises(IsADirectoryError, match="directory"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=ArchiveLimits(
                max_member_bytes=1024,
                max_total_bytes=4096,
                max_members=10,
            ),
        )

    assert not list(output_dir.iterdir()), (
        "cleanup must remove the written child and the blocking directory"
    )


def test_extract_accepts_a_multi_chunk_member_within_both_budgets(
    tmp_path: pth.Path,
) -> None:
    """A member read over many chunks is charged once per chunk."""
    member_bytes = b"a" * (1024 * 1024)
    archive_bytes = _zip_bytes({"large-baseline.json": member_bytes})
    output_dir = tmp_path / "output"

    extracted = extract_artefact_archive(
        archive_bytes=archive_bytes,
        output_dir=output_dir,
        limits=ArchiveLimits(
            max_member_bytes=2 * 1024 * 1024,
            max_total_bytes=4 * 1024 * 1024,
            max_members=10,
        ),
    )

    assert [path.name for path in extracted] == ["large-baseline.json"], (
        "the multi-chunk member should extract"
    )
    assert extracted[0].stat().st_size == len(member_bytes), (
        "the whole member should reach disk"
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
            limits=ArchiveLimits(
                max_member_bytes=1024,
                max_total_bytes=4096,
                max_members=10,
            ),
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
            limits=ArchiveLimits(
                max_member_bytes=1024,
                max_total_bytes=4096,
                max_members=10,
            ),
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
    assert [path.name for path in extracted] == ["a.json", ".backup-0"]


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
        limits=ArchiveLimits(
            max_member_bytes=1024,
            max_total_bytes=4096,
            max_members=10,
        ),
    )

    assert [path.name for path in extracted] == ["main-plan.json"], (
        "extraction should report the published destination"
    )
    assert existing.read_text(encoding="utf-8") == '{"new": true}', (
        "the staged file should replace the existing destination"
    )


def test_extract_writes_ordinary_baseline_artefacts_within_budgets(
    tmp_path: pth.Path,
) -> None:
    """Ordinary nested baseline artefacts extract when every budget is met."""
    archive_bytes = _zip_bytes({
        "main-plan.json": b'{"dry_run": true}',
        "nested/main-throughput.json": b'{"results": []}',
    })
    output_dir = tmp_path / "output"

    extracted = extract_artefact_archive(
        archive_bytes=archive_bytes,
        output_dir=output_dir,
        limits=ArchiveLimits(
            max_member_bytes=1024,
            max_total_bytes=4096,
            max_members=10,
        ),
    )

    assert [path.name for path in extracted] == [
        "main-plan.json",
        "main-throughput.json",
    ], "extraction should report the written baseline files"
    assert extracted[1].read_bytes() == b'{"results": []}', (
        "the nested baseline file should hold the archived bytes"
    )
