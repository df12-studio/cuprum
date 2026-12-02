"""Regression tests for bounded benchmark artefact extraction.

The HTTP download cap bounds compressed bytes only. These tests pin the
expanded-size policy: declared and observed per-member limits, an aggregate
limit across members, a member-count limit, and cleanup of partial outputs.
"""

from __future__ import annotations

import io
import os
import typing as typ
import zipfile

import pytest

from benchmarks._artefact_archive import (
    _EXTRACTION_CHUNK_BYTES,
    ArchiveLimits,
    extract_artefact_archive,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


def _zip_bytes(members: cabc.Mapping[str, bytes]) -> bytes:
    """Build a compressed in-memory ZIP archive from member contents."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class _FakeMember:
    """Minimal ``ZipInfo`` stand-in with a controllable declared size."""

    def __init__(self, filename: str, *, declared_size: int) -> None:
        """Record the member name and the size the archive declares."""
        self.filename = filename
        self.file_size = declared_size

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


def test_extract_rejects_member_declaring_more_than_member_budget(
    tmp_path: pth.Path,
) -> None:
    """A member whose declared expansion exceeds its ceiling is rejected."""
    archive_bytes = _zip_bytes({"baseline.json": b"a" * 4096})
    output_dir = tmp_path / "output"

    with pytest.raises(ValueError, match="exceeding the limit of 1024"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=ArchiveLimits(
                max_member_bytes=1024,
                max_total_bytes=1 << 20,
                max_members=10,
            ),
        )

    assert not list(output_dir.iterdir()), "no output should be written"


def test_extract_rejects_declared_total_above_archive_budget(
    tmp_path: pth.Path,
) -> None:
    """Members individually under budget are rejected once they sum over it."""
    archive_bytes = _zip_bytes({
        "first.json": b"a" * 800,
        "second.json": b"b" * 800,
    })
    output_dir = tmp_path / "output"

    with pytest.raises(ValueError, match="exceeding the limit of 1200"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=ArchiveLimits(
                max_member_bytes=1024,
                max_total_bytes=1200,
                max_members=10,
            ),
        )

    assert not list(output_dir.iterdir()), "no output should be written"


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


def test_extract_stops_observed_member_growth_at_member_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """The streaming counter rejects expansion the declaration understates."""
    members = [_FakeMember("grows.json", declared_size=8)]
    stream = _FakeStream(total=64, chunk=8)
    monkeypatch.setattr(
        "benchmarks._artefact_archive.zipfile.ZipFile",
        lambda *_args, **_kwargs: _FakeArchive(members, {"grows.json": stream}),
    )

    with pytest.raises(ValueError, match="exceeds 16 expanded bytes"):
        extract_artefact_archive(
            archive_bytes=b"not-inspected",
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
            archive_bytes=b"not-inspected",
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


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="POSIX non-root permissions are required",
)
def test_extract_leaves_an_unwritable_existing_file_untouched(
    tmp_path: pth.Path,
) -> None:
    """A failed open must not remove a file the extraction never wrote."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    locked = output_dir / "locked.json"
    locked.write_text('{"keep": true}', encoding="utf-8")
    locked.chmod(0o444)
    archive_bytes = _zip_bytes({"locked.json": b'{"replace": true}'})

    with pytest.raises(PermissionError):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=ArchiveLimits(
                max_member_bytes=1024,
                max_total_bytes=4096,
                max_members=10,
            ),
        )

    assert locked.read_text(encoding="utf-8") == '{"keep": true}', (
        "a failed open must not remove the pre-existing file"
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
