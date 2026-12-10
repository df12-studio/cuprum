"""Regression tests for ambiguous benchmark artefact member layouts.

Two records that name the same destination, differ only by case, or disagree
about whether a path is a file or a directory must be rejected before any
member is staged. The case-insensitive policy is lexical, so it applies on
every filesystem rather than only on a volume that folds case.
"""

from __future__ import annotations

import typing as typ

import pytest

from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import (
    assert_extraction_rejected,
    ordered_zip_bytes,
)
from cuprum.unittests._artefact_archive_support import zip_bytes as _zip_bytes

if typ.TYPE_CHECKING:
    import pathlib as pth


def _duplicate_name_archive() -> bytes:
    """Return an archive holding two records with the same name."""
    return ordered_zip_bytes([
        ("dup.json", b"one"),
        ("dup.json", b"two"),
    ])


def test_extract_rejects_duplicate_member_names(tmp_path: pth.Path) -> None:
    """Two records naming the same file are rejected during planning."""
    assert_extraction_rejected(
        tmp_path,
        _duplicate_name_archive(),
        limits=_limits(),
        match="collides with an earlier member.*duplicate member name",
    )


def test_extract_rejects_case_colliding_member_names(tmp_path: pth.Path) -> None:
    """Members differing only by case collide on a case-insensitive volume."""
    assert_extraction_rejected(
        tmp_path,
        _zip_bytes({"Baseline.json": b"one", "baseline.json": b"two"}),
        limits=_limits(),
        match="collides with an earlier member.*case-insensitive collision",
    )


@pytest.mark.parametrize(
    "members",
    [
        pytest.param(
            (("nested", b"not-a-directory"), ("nested/child.json", b"{}")),
            id="file-before-child",
        ),
        pytest.param(
            (("nested/child.json", b"{}"), ("nested", b"not-a-directory")),
            id="child-before-file",
        ),
    ],
)
def test_extract_rejects_file_directory_prefix_collisions(
    tmp_path: pth.Path,
    members: tuple[tuple[str, bytes], ...],
) -> None:
    """A file cannot also be a directory prefix for another member."""
    assert_extraction_rejected(
        tmp_path,
        ordered_zip_bytes(members),
        limits=_limits(),
        match="collides with an earlier member",
    )


def test_extract_rejects_duplicate_directory_records(tmp_path: pth.Path) -> None:
    """Two directory records naming the same path are rejected."""
    assert_extraction_rejected(
        tmp_path,
        ordered_zip_bytes([("dir/", b""), ("dir/", b"")]),
        limits=_limits(),
        match="collides with an earlier member.*duplicate member name",
    )


def test_extract_rejects_case_colliding_directory_records(
    tmp_path: pth.Path,
) -> None:
    """Directory records differing only by case are rejected."""
    assert_extraction_rejected(
        tmp_path,
        ordered_zip_bytes([("Dir/", b""), ("dir/", b"")]),
        limits=_limits(),
        match="collides with an earlier member.*case-insensitive collision",
    )


def test_extract_rejects_duplicate_root_directory_records(
    tmp_path: pth.Path,
) -> None:
    """The root directory record is also subject to duplicate detection."""
    assert_extraction_rejected(
        tmp_path,
        ordered_zip_bytes([("./", b""), ("./", b"")]),
        limits=_limits(),
        match="collides with an earlier member.*duplicate member name",
    )


def test_extract_rejects_lexically_equivalent_member_names(
    tmp_path: pth.Path,
) -> None:
    """Names that normalize to the same destination are rejected."""
    assert_extraction_rejected(
        tmp_path,
        ordered_zip_bytes([
            ("nested/child.json", b"one"),
            ("nested//child.json", b"two"),
        ]),
        limits=_limits(),
        match="collides with an earlier member.*duplicate member name",
    )


def test_extract_rejects_a_file_member_naming_the_output_root(
    tmp_path: pth.Path,
) -> None:
    """A file record with no components would open the output root for writing."""
    assert_extraction_rejected(
        tmp_path,
        ordered_zip_bytes([(".", b"{}")]),
        limits=_limits(),
        match="archive member path escapes output directory",
    )
