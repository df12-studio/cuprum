"""Regression tests for ZIP member header invariants.

These cases pin the local-header, descriptor-flag, data-descriptor, ZIP64
local-size, and truncation rules that the bounded reader applies before it
publishes a member.
"""

from __future__ import annotations

import typing as typ
import zipfile

import pytest

from benchmarks._artefact_archive import extract_artefact_archive
from cuprum.unittests._artefact_archive_header_support import (
    _central_compressed_size,
    _extend_compressed_size_past_region,
    _patch_central_descriptor_flag,
    _patch_descriptor_field,
    _patch_local_crc,
    _patch_local_descriptor_flag,
    _patch_local_name_length,
    _patch_local_size,
    _patch_second_local_crc,
    _patch_zip64_extra_id,
    _patch_zip64_extra_size,
    _patch_zip64_local_extra,
    _remove_descriptor,
    _truncate_descriptor,
    _truncate_first_header_to_next_member,
    _truncated_local_header_archive,
)
from cuprum.unittests._artefact_archive_stream_support import (
    signature_crc_descriptor_archive,
    streamed_directory_archive,
    streamed_stored_archive,
    unsigned_descriptor_archive,
    zip64_descriptor_archive,
    zip64_local_header_archive,
)
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import (
    assert_extraction_rejected,
    published_names,
    streamed_member_archive,
)
from cuprum.unittests._artefact_archive_support import zip_bytes as _zip_bytes

if typ.TYPE_CHECKING:
    import pathlib as pth

_BASELINE_ARCHIVE = _zip_bytes({"baseline.json": b'{"baseline": true}'})


def _extract(tmp_path: pth.Path, archive_bytes: bytes) -> tuple[pth.Path, ...]:
    """Extract *archive_bytes* into a private output directory."""
    return extract_artefact_archive(
        archive_bytes=archive_bytes,
        output_dir=tmp_path / "output",
        limits=_limits(),
    )


@pytest.mark.parametrize(
    ("archive_bytes", "expected_name", "expected_bytes"),
    [
        pytest.param(
            streamed_member_archive(),
            "streamed.json",
            b'{"streamed": true}',
            id="signed-descriptor",
        ),
        pytest.param(
            unsigned_descriptor_archive(),
            "unsigned.json",
            b'{"unsigned": true}',
            id="unsigned-descriptor",
        ),
        pytest.param(
            zip64_local_header_archive(),
            "local-zip64.json",
            b'{"local": true}',
            id="zip64-local-sizes",
        ),
        pytest.param(
            zip64_descriptor_archive(),
            "streamed-zip64.json",
            b'{"zip64": true}',
            id="zip64-descriptor",
        ),
    ],
)
def test_extract_accepts_valid_member_headers(
    tmp_path: pth.Path,
    archive_bytes: bytes,
    expected_name: str,
    expected_bytes: bytes,
) -> None:
    """Accepted member variants publish their declared bytes."""
    extracted = _extract(tmp_path, archive_bytes)

    assert [path.name for path in extracted] == [expected_name], (
        "the accepted member should be the only published file"
    )
    assert extracted[0].read_bytes() == expected_bytes, (
        "the accepted member should hold the archived bytes"
    )


def test_extract_accepts_an_unsigned_descriptor_using_the_signature_crc(
    tmp_path: pth.Path,
) -> None:
    """An unsigned descriptor whose CRC equals the signature is accepted."""
    extracted = _extract(tmp_path, signature_crc_descriptor_archive())

    assert [path.name for path in extracted] == ["collision.bin"], (
        "the collision member should be published"
    )
    assert extracted[0].read_bytes() == b"\xac\x0a\x7a\xd5", (
        "the collision member should hold the archived bytes"
    )


def _broken_descriptor(
    *,
    field: typ.Literal["crc", "compressed", "uncompressed"],
    value: int,
) -> bytes:
    """Return a streamed archive with one descriptor field changed."""
    return _patch_descriptor_field(
        streamed_member_archive(),
        field=field,
        value=value,
        zip64=False,
    )


@pytest.mark.parametrize(
    ("archive_bytes", "match"),
    [
        pytest.param(
            _patch_central_descriptor_flag(_BASELINE_ARCHIVE),
            "mismatched descriptor flags",
            id="flag-central-only",
        ),
        pytest.param(
            _patch_local_descriptor_flag(_BASELINE_ARCHIVE),
            "mismatched descriptor flags",
            id="flag-local-only",
        ),
        pytest.param(
            _patch_local_crc(_BASELINE_ARCHIVE, 0),
            "mismatched local CRC",
            id="local-crc",
        ),
        pytest.param(
            _patch_local_size(_BASELINE_ARCHIVE, compressed=1),
            "mismatched local sizes",
            id="local-compressed-size",
        ),
        pytest.param(
            _patch_local_size(_BASELINE_ARCHIVE, uncompressed=1),
            "mismatched local sizes",
            id="local-uncompressed-size",
        ),
        pytest.param(
            _broken_descriptor(field="crc", value=0),
            "disagrees with its central record",
            id="descriptor-crc",
        ),
        pytest.param(
            _broken_descriptor(field="compressed", value=1),
            "disagrees with its central record",
            id="descriptor-compressed-size",
        ),
        pytest.param(
            _broken_descriptor(field="uncompressed", value=1),
            "disagrees with its central record",
            id="descriptor-uncompressed-size",
        ),
        pytest.param(
            _remove_descriptor(streamed_member_archive()),
            "missing its data descriptor",
            id="missing-descriptor",
        ),
        pytest.param(
            _truncate_descriptor(streamed_member_archive(), keep=8),
            "truncated data descriptor",
            id="truncated-descriptor",
        ),
        pytest.param(
            _patch_local_size(
                _zip_bytes({"baseline.json": b"{}"}),
                compressed=0xFFFFFFFF,
                uncompressed=0xFFFFFFFF,
            ),
            "without a ZIP64 extra field",
            id="missing-extra-field",
        ),
        pytest.param(
            _patch_zip64_local_extra(
                zip64_local_header_archive(),
                compressed=1,
            ),
            "mismatched ZIP64 local sizes",
            id="mismatched-local-size",
        ),
        pytest.param(
            _patch_zip64_extra_size(zip64_descriptor_archive(), 0),
            "truncated ZIP64 extra field",
            id="truncated-extra-field",
        ),
        pytest.param(
            _patch_zip64_extra_size(zip64_local_header_archive(), 0xFFFF),
            "truncated local extra field",
            id="truncated-local-extra",
        ),
        pytest.param(
            _patch_zip64_extra_id(
                _patch_zip64_extra_size(zip64_local_header_archive(), 10),
                0x0002,
            ),
            "malformed local extra field",
            id="malformed-local-extra",
        ),
        pytest.param(
            _extend_compressed_size_past_region(_zip_bytes({"a.json": b"aaaa"})),
            "extends past its member region",
            id="compressed-size-past-region",
        ),
        pytest.param(
            _patch_descriptor_field(
                zip64_descriptor_archive(),
                field="compressed",
                value=1,
                zip64=True,
            ),
            "disagrees with its central record",
            id="zip64-descriptor-mismatch",
        ),
        pytest.param(
            _patch_zip64_extra_id(zip64_descriptor_archive(), 0x0002),
            "without a ZIP64 extra field",
            id="wrong-zip64-extra-id",
        ),
        pytest.param(
            _patch_zip64_local_extra(
                zip64_local_header_archive(),
                uncompressed=1,
            ),
            "mismatched ZIP64 local sizes",
            id="uncompressed-local-size-mismatch",
        ),
    ],
)
def test_extract_rejects_inconsistent_members(
    tmp_path: pth.Path,
    archive_bytes: bytes,
    match: str,
) -> None:
    """Local metadata and descriptors must agree with the central record."""
    assert_extraction_rejected(
        tmp_path,
        archive_bytes,
        limits=_limits(),
        match=match,
        error=zipfile.BadZipFile,
    )


def test_extract_rejects_a_truncated_local_header(tmp_path: pth.Path) -> None:
    """A local header with fewer than thirty region bytes is rejected."""
    assert_extraction_rejected(
        tmp_path,
        _truncated_local_header_archive(),
        limits=_limits(),
        match="truncated local header",
        error=zipfile.BadZipFile,
    )


def test_extract_rejects_variable_fields_past_the_member_region(
    tmp_path: pth.Path,
) -> None:
    """A name length that leaves the member region is rejected before decoding."""
    archive_bytes = _patch_local_name_length(
        _zip_bytes({"baseline.json": b"{}"}),
        0xFFFF,
    )

    assert_extraction_rejected(
        tmp_path,
        archive_bytes,
        limits=_limits(),
        match="truncated local header",
        error=zipfile.BadZipFile,
    )


def test_extract_rejects_a_directory_member_with_disagreeing_flags(
    tmp_path: pth.Path,
) -> None:
    """Directory members are subject to the same header invariants."""
    archive_bytes = bytearray(_zip_bytes({"dir/": b"", "file.json": b"{}"}))
    flags = int.from_bytes(archive_bytes[6:8], "little")
    archive_bytes[6:8] = (flags | 0x8).to_bytes(2, "little")

    assert_extraction_rejected(
        tmp_path,
        bytes(archive_bytes),
        limits=_limits(),
        match="mismatched descriptor flags",
        error=zipfile.BadZipFile,
    )


def test_extract_accepts_a_streamed_stored_member(tmp_path: pth.Path) -> None:
    """A STORED member written with a descriptor extracts normally."""
    extracted = _extract(tmp_path, streamed_stored_archive())

    assert [path.name for path in extracted] == ["stored.json"], (
        "the streamed STORED member should be published"
    )
    assert extracted[0].read_bytes() == b'{"stored": true}', (
        "the streamed STORED member should hold the archived bytes"
    )


@pytest.mark.parametrize(
    "archive_bytes",
    [
        pytest.param(
            _patch_local_size(
                zip64_local_header_archive(),
                uncompressed=len(b'{"local": true}'),
            ),
            id="compressed-sentinel",
        ),
        pytest.param(
            _patch_local_size(
                zip64_local_header_archive(),
                compressed=_central_compressed_size(zip64_local_header_archive()),
            ),
            id="uncompressed-sentinel",
        ),
    ],
)
def test_extract_accepts_a_local_zip64_single_sentinel(
    tmp_path: pth.Path,
    archive_bytes: bytes,
) -> None:
    """A ZIP64 extra supplies the one sentinel local size."""
    extracted = _extract(tmp_path, archive_bytes)

    assert extracted[0].read_bytes() == b'{"local": true}', (
        "the member should hold the archived bytes"
    )


def test_extract_rejects_a_malformed_directory_descriptor(
    tmp_path: pth.Path,
) -> None:
    """Directory descriptor values are checked against the central record."""
    archive_bytes = _patch_descriptor_field(
        streamed_directory_archive(),
        field="crc",
        value=1,
        zip64=False,
    )

    assert_extraction_rejected(
        tmp_path,
        archive_bytes,
        limits=_limits(),
        match="disagrees with its central record",
        error=zipfile.BadZipFile,
    )


def test_extract_rejects_a_header_truncated_at_the_next_member(
    tmp_path: pth.Path,
) -> None:
    """A header that runs into the next member's region is truncated."""
    archive_bytes = _truncate_first_header_to_next_member(
        _zip_bytes({"a.json": b"aaaa", "b.json": b"bbbb"})
    )

    assert_extraction_rejected(
        tmp_path,
        archive_bytes,
        limits=_limits(),
        match="truncated local header",
        error=zipfile.BadZipFile,
    )


def test_extract_preserves_output_on_a_late_metadata_failure(
    tmp_path: pth.Path,
) -> None:
    """A later metadata failure leaves published files and staging untouched."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "first.json"
    existing.write_text("keep", encoding="utf-8")
    archive_bytes = _patch_second_local_crc(
        _zip_bytes({"first.json": b"{}", "second.json": b"{}"})
    )

    with pytest.raises(zipfile.BadZipFile, match="mismatched local CRC"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == "keep", (
        "the existing output must survive a late rejection"
    )
    assert published_names(output_dir) == ["first.json"], (
        "staging must be removed without publishing the rejected archive"
    )
