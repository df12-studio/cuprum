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

from benchmarks._artefact_archive import (
    _EXTRACTION_CHUNK_BYTES,
    ArchiveLimits,
    extract_artefact_archive,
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


class _FakeMember:
    """Minimal ``ZipInfo`` stand-in with a controllable declared size."""

    def __init__(self, filename: str, *, declared_size: int) -> None:
        """Record the member name and the size the archive declares."""
        self.filename = filename
        self.file_size = declared_size
        self.compress_type = zipfile.ZIP_DEFLATED

    @staticmethod
    def is_dir() -> bool:
        """Report that the fake member is a regular file."""
        return False


class _FakeStream:
    """Source stream that expands to *total* bytes in bounded reads."""

    def __init__(self, *, total: int, chunk: int) -> None:
        """Record how far the member expands and the per-read increment."""
        self._remaining = total
        self._chunk = chunk
        self.bytes_read = 0
        self.read_sizes: list[int] = []

    def __enter__(self) -> _FakeStream:
        """Return this stream for use as a context manager."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Leave the context without suppressing exceptions."""

    def read(self, size: int) -> bytes:
        """Return the next bounded chunk, or signal EOF."""
        self.read_sizes.append(size)
        if self._remaining <= 0:
            return b""
        amount = min(size, self._chunk, self._remaining)
        self._remaining -= amount
        self.bytes_read += amount
        return b"x" * amount


class _FakeArchive:
    """Archive stand-in returning prebuilt members and expansion streams."""

    def __init__(
        self,
        members: cabc.Sequence[_FakeMember],
        streams: cabc.Mapping[str, _FakeStream],
    ) -> None:
        """Record the members and the stream each member name resolves to."""
        self._members = members
        self._streams = streams

    def __enter__(self) -> _FakeArchive:
        """Return this archive for use as a context manager."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Leave the context without suppressing exceptions."""

    def infolist(self) -> list[_FakeMember]:
        """Return the declared members in archive order."""
        return list(self._members)

    def open(self, member: _FakeMember, *, mode: str) -> _FakeStream:
        """Return the expansion stream registered for *member*."""
        assert mode == "r", "archive members should be opened for reading"
        return self._streams[member.filename]


def _assert_extraction_rejected(
    tmp_path: pth.Path,
    archive_bytes: bytes,
    *,
    limits: ArchiveLimits,
    match: str,
) -> None:
    """Assert extraction rejects the archive and publishes nothing."""
    output_dir = tmp_path / "output"
    with pytest.raises(ValueError, match=match):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=limits,
        )
    assert not list(output_dir.iterdir()), "no output should be written"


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

    def fail_open(*_args: object, **_kwargs: object) -> typ.NoReturn:
        """Fail if extraction starts decompressing before the size check."""
        msg = "declared-size rejection must precede decompression"
        raise AssertionError(msg)

    monkeypatch.setattr(zipfile.ZipFile, "open", fail_open)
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


def test_extract_bounds_an_understated_real_member(
    tmp_path: pth.Path,
) -> None:
    """A real archive that understates its size yields only declared bytes."""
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
    output_dir = tmp_path / "output"

    extracted = extract_artefact_archive(
        archive_bytes=archive_bytes,
        output_dir=output_dir,
        limits=ArchiveLimits(
            max_member_bytes=4096,
            max_total_bytes=8192,
            max_members=10,
        ),
    )

    assert [path.name for path in extracted] == ["understated.json"]
    assert extracted[0].stat().st_size == declared_size, (
        "the ZIP reader must stop at the declared expansion"
    )


def test_extract_stops_observed_member_growth_at_member_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """The streaming counter rejects expansion the declaration understates."""
    members = [_FakeMember("grows.json", declared_size=8)]
    stream = _FakeStream(total=64, chunk=8)
    # The payload only satisfies the directory preflight; the patched reader
    # supplies the member whose expansion the streaming counter sees.
    archive_bytes = _zip_bytes({"placeholder.json": b"x"})
    monkeypatch.setattr(
        "benchmarks._artefact_archive.zipfile.ZipFile",
        lambda *_args, **_kwargs: _FakeArchive(members, {"grows.json": stream}),
    )

    with pytest.raises(ValueError, match="exceeds 16 expanded bytes"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=tmp_path / "output",
            limits=ArchiveLimits(
                max_member_bytes=16,
                max_total_bytes=100,
                max_members=10,
            ),
        )

    assert stream.bytes_read == 24, "the counter should stop at the first overrun"
    assert set(stream.read_sizes) == {_EXTRACTION_CHUNK_BYTES}, (
        "members must stream in bounded chunks"
    )


def test_extract_stops_total_growth_and_removes_partial_outputs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """The aggregate counter rejects an overrun and removes every partial file."""
    members = [
        _FakeMember("first.json", declared_size=4),
        _FakeMember("second.json", declared_size=8),
    ]
    first_stream = _FakeStream(total=4, chunk=2)
    second_stream = _FakeStream(total=64, chunk=8)
    # The payload only satisfies the directory preflight; the patched reader
    # supplies the members whose expansion the counters see.
    archive_bytes = _zip_bytes({"placeholder.json": b"x"})
    monkeypatch.setattr(
        "benchmarks._artefact_archive.zipfile.ZipFile",
        lambda *_args, **_kwargs: _FakeArchive(
            members,
            {"first.json": first_stream, "second.json": second_stream},
        ),
    )
    output_dir = tmp_path / "output"

    with pytest.raises(ValueError, match="expanded size exceeds 16 bytes"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=ArchiveLimits(
                max_member_bytes=32,
                max_total_bytes=16,
                max_members=10,
            ),
        )

    assert second_stream.bytes_read == 16, "the aggregate counter should stop early"
    assert not list(output_dir.iterdir()), (
        "the completed and partial members must both be removed"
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
