"""Regression tests for bounded benchmark artefact extraction.

The HTTP download cap bounds compressed bytes only. These tests pin the
expanded-size policy: declared and observed per-member limits, an aggregate
limit across members, a member-count limit, and cleanup of partial outputs.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ
import zipfile
import zlib

import pytest

from benchmarks._artefact_archive import ArchiveLimits, extract_artefact_archive
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import deflate_boundary_archive
from cuprum.unittests._artefact_archive_support import (
    zip_bytes as _zip_bytes,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


def _patch_declared_size(
    archive_bytes: bytes,
    *,
    filename: bytes,
    declared_size: int,
    declared_crc: int,
) -> bytes:
    """Rewrite one member's declared size and CRC in both ZIP headers."""
    patched = bytearray(archive_bytes)
    central = patched.find(b"PK\x01\x02")
    assert central >= 0, "fixture should contain a central directory record"
    name_start = central + 46
    assert bytes(patched[name_start : name_start + len(filename)]) == filename
    patched[central + 16 : central + 20] = declared_crc.to_bytes(4, "little")
    patched[central + 24 : central + 28] = declared_size.to_bytes(4, "little")
    local = int.from_bytes(patched[central + 42 : central + 46], "little")
    assert bytes(patched[local : local + 4]) == b"PK\x03\x04"
    patched[local + 14 : local + 18] = declared_crc.to_bytes(4, "little")
    patched[local + 22 : local + 26] = declared_size.to_bytes(4, "little")
    return bytes(patched)


def _assert_extraction_rejected(
    tmp_path: pth.Path,
    archive_bytes: bytes,
    *,
    limits: ArchiveLimits,
    match: str,
    error: type[Exception] = ValueError,
) -> None:
    """Assert extraction rejects the archive and publishes nothing."""
    output_dir = tmp_path / "output"
    with pytest.raises(error, match=match):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=limits,
        )
    assert not output_dir.exists() or not list(output_dir.iterdir()), (
        "no output should be published"
    )


def test_extract_rejects_member_declaring_more_than_member_budget(
    tmp_path: pth.Path,
) -> None:
    """A member whose declared expansion exceeds its ceiling is rejected."""
    _assert_extraction_rejected(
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
    _assert_extraction_rejected(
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
        "benchmarks._artefact_archive._stream_member_to_disk",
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
    _assert_extraction_rejected(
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


def test_extract_rejects_an_understated_real_member(
    tmp_path: pth.Path,
) -> None:
    """A member that expands past its declaration is rejected."""
    content = b"a" * (64 * 1024)
    archive_bytes = _zip_bytes({"understated.json": content})
    assert len(archive_bytes) < 4096, "fixture should be a small archive"
    declared_size = 1024
    archive_bytes = _patch_declared_size(
        archive_bytes,
        filename=b"understated.json",
        declared_size=declared_size,
        declared_crc=zlib.crc32(content[:declared_size]),
    )

    _assert_extraction_rejected(
        tmp_path,
        archive_bytes,
        limits=_limits(max_member_bytes=4096, max_total_bytes=8192),
        match="expands beyond",
        error=zipfile.BadZipFile,
    )


def _central_record(archive_bytes: bytearray) -> int:
    """Return the first central-directory record's offset."""
    central = archive_bytes.find(b"PK\x01\x02")
    assert central >= 0, "fixture should contain a central directory record"
    return central


def _truncate_deflate(archive_bytes: bytearray) -> None:
    """Shorten the declared compressed size to truncate the stream."""
    central = _central_record(archive_bytes)
    archive_bytes[central + 20 : central + 24] = (4).to_bytes(4, "little")


def _corrupt_crc(archive_bytes: bytearray) -> None:
    """Replace the member CRC with a mismatching value."""
    central = _central_record(archive_bytes)
    archive_bytes[central + 16 : central + 20] = (0).to_bytes(4, "little")
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local + 14 : local + 18] = (0).to_bytes(4, "little")


def _mismatch_stored_sizes(archive_bytes: bytearray) -> None:
    """Declare a STORED member smaller than its data."""
    central = _central_record(archive_bytes)
    archive_bytes[central + 24 : central + 28] = (1024).to_bytes(4, "little")


def _mark_encrypted(archive_bytes: bytearray) -> None:
    """Set the encryption flag in both headers."""
    central = _central_record(archive_bytes)
    archive_bytes[central + 8 : central + 10] = (1).to_bytes(2, "little")
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local + 6 : local + 8] = (1).to_bytes(2, "little")


def _corrupt_stored_payload(archive_bytes: bytearray) -> None:
    """Flip a STORED payload byte without changing the declared sizes."""
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    name_length = int.from_bytes(archive_bytes[local + 26 : local + 28], "little")
    extra_length = int.from_bytes(archive_bytes[local + 28 : local + 30], "little")
    data_start = local + 30 + name_length + extra_length
    archive_bytes[data_start] ^= 0xFF


def _mismatch_local_name(archive_bytes: bytearray) -> None:
    """Change the local filename without touching the central directory."""
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local + 30] = ord("b")


@dc.dataclass(frozen=True, slots=True)
class _MalformedMember:
    """Describe one malformed-member fixture and its expected rejection."""

    compression: int
    mutate: cabc.Callable[[bytearray], None]
    match: str
    error: type[Exception]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_truncate_deflate,
                match="truncated",
                error=zipfile.BadZipFile,
            ),
            id="truncated-deflate",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_corrupt_crc,
                match="bad CRC",
                error=zipfile.BadZipFile,
            ),
            id="bad-crc",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_STORED,
                mutate=_mismatch_stored_sizes,
                match="inconsistent STORED",
                error=zipfile.BadZipFile,
            ),
            id="stored-size-mismatch",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_STORED,
                mutate=_corrupt_stored_payload,
                match="bad CRC",
                error=zipfile.BadZipFile,
            ),
            id="stored-corrupt-payload",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_mismatch_local_name,
                match="mismatched local name",
                error=zipfile.BadZipFile,
            ),
            id="local-name-mismatch",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_mark_encrypted,
                match="encrypted",
                error=ValueError,
            ),
            id="encrypted",
        ),
    ],
)
def test_extract_rejects_malformed_members(
    tmp_path: pth.Path,
    case: _MalformedMember,
) -> None:
    """A structurally invalid member is rejected before publication."""
    archive_bytes = bytearray(
        _zip_bytes({"member.json": b"a" * 4096}, compression=case.compression)
    )
    case.mutate(archive_bytes)

    _assert_extraction_rejected(
        tmp_path,
        bytes(archive_bytes),
        limits=_limits(max_member_bytes=8192, max_total_bytes=8192),
        match=case.match,
        error=case.error,
    )


def test_extract_accepts_a_stream_ending_at_the_chunk_boundary(
    tmp_path: pth.Path,
) -> None:
    """A DEFLATE stream ending exactly on the chunk boundary is accepted."""
    extracted = extract_artefact_archive(
        archive_bytes=deflate_boundary_archive(),
        output_dir=tmp_path / "output",
        limits=_limits(max_member_bytes=70_000, max_total_bytes=70_000),
    )

    assert [path.stat().st_size for path in extracted] == [65_531], (
        "the boundary-sized member should publish its declared bytes"
    )


def test_extract_rejects_trailing_bytes_after_the_chunk_boundary(
    tmp_path: pth.Path,
) -> None:
    """Unread compressed bytes after a boundary-ending stream are rejected."""
    _assert_extraction_rejected(
        tmp_path,
        deflate_boundary_archive(trailing_bytes=b"\x00"),
        limits=_limits(max_member_bytes=70_000, max_total_bytes=70_000),
        match="trailing",
        error=zipfile.BadZipFile,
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
