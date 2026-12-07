"""Regression tests for benchmark artefact archive preflight checks.

These cases pin the end-record, ZIP64, and directory-shape rejection that runs
before ``ZipFile`` constructs its central directory.
"""

from __future__ import annotations

import typing as typ
import zipfile

import pytest

from cuprum.unittests._artefact_archive_support import (
    _PreflightRejection,
    assert_rejected_before_zip,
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


def _set_zip64_sentinels(archive_bytes: bytearray) -> None:
    """Set the conventional end-record directory fields to their sentinels."""
    eocd_offset = archive_bytes.rfind(b"PK\x05\x06")
    assert eocd_offset >= 0, "fixture should contain an end record"
    archive_bytes[eocd_offset + 16 : eocd_offset + 20] = b"\xff\xff\xff\xff"


def _set_zip64_locator(archive_bytes: bytearray) -> None:
    """Plant a ZIP64 locator pointing at a ZIP64 end record."""
    eocd_offset = archive_bytes.rfind(b"PK\x05\x06")
    assert eocd_offset >= 20, "fixture should carry a trailing end record"
    central = archive_bytes.find(b"PK\x01\x02")
    assert central >= 0, "fixture should contain a central directory record"
    archive_bytes[central : central + 4] = b"PK\x06\x06"
    locator = eocd_offset - 20
    archive_bytes[locator : locator + 4] = b"PK\x06\x07"
    archive_bytes[locator + 8 : locator + 16] = central.to_bytes(8, "little")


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

    assert_rejected_before_zip(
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

    assert_rejected_before_zip(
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
    assert_rejected_before_zip(
        monkeypatch,
        tmp_path,
        case=_PreflightRejection(
            archive_bytes=b"not a zip archive",
            limits=_limits(),
            match="end-of-central-directory",
            error=zipfile.BadZipFile,
        ),
    )
