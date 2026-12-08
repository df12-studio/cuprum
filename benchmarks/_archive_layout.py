"""Lexical destination policy for artefact archive members.

Member names arrive from an untrusted archive. A name may escape the output
directory, repeat another member, differ only by case, or use a file where
another member expects a directory. The policy is lexical and runs on every
host, so an archive accepted on a case-sensitive filesystem cannot become
ambiguous when its output is consumed on a case-insensitive one. This module
performs no filesystem I/O.
"""

from __future__ import annotations

import dataclasses as dc
import string
import typing as typ
import unicodedata

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth

_MEMBER_ESCAPES = "archive member path escapes output directory: {name!r}"
_MEMBER_COLLIDES = (
    "archive member {name!r} collides with an earlier member {earlier!r} ({reason})"
)
_DUPLICATE_NAME = "duplicate member name"
_CASE_COLLISION = "case-insensitive collision"
_FILE_AS_DIRECTORY = "file member is used as a directory"
_FILE_REPLACES_DIRECTORY = "file member replaces a directory"
_DIRECTORY_REPLACES_FILE = "directory record replaces a file"


@dc.dataclass(frozen=True, slots=True)
class MemberDestination:
    """A validated archive file member and its absolute destination.

    Attributes
    ----------
    archive_name : str
        Member name exactly as recorded in the archive.
    destination : pathlib.Path
        Absolute path under the extraction output root.
    """

    archive_name: str
    destination: pth.Path


def _reject_escape(name: str) -> typ.NoReturn:
    """Reject a member name that would leave the output directory."""
    msg = _MEMBER_ESCAPES.format(name=name)
    raise ValueError(msg)


def _reject_collision(name: str, earlier: str, reason: str) -> typ.NoReturn:
    """Reject a member name that conflicts with an earlier member."""
    msg = _MEMBER_COLLIDES.format(name=name, earlier=earlier, reason=reason)
    raise ValueError(msg)


def _is_directory_name(name: str) -> bool:
    """Return whether a member name marks a directory record."""
    return name.endswith("/")


def _is_drive_component(part: str) -> bool:
    """Return whether *part* is a Windows drive qualifier."""
    return part.endswith(":") and part[:-1] in string.ascii_letters


def _member_parts(name: str) -> tuple[str, ...]:
    """Split a member name into normalized parts, rejecting escapes."""
    # ZIP names use `/`; a Windows separator inside a name would change its
    # meaning on that host, so both separators are normalized here.
    normalized = name.replace("\\", "/")
    if normalized.startswith("/"):
        _reject_escape(name)
    parts: list[str] = []
    for part in normalized.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if not parts:
                _reject_escape(name)
            parts.pop()
            continue
        if _is_drive_component(part):
            # Joining a drive-qualified component would discard the output
            # root on Windows.
            _reject_escape(name)
        parts.append(part)
    return tuple(parts)


def _folded_key(parts: tuple[str, ...]) -> str:
    """Return the case-insensitive identity of a member path."""
    return "/".join(unicodedata.normalize("NFC", part).casefold() for part in parts)


def _collision_reason(earlier: str, name: str) -> str:
    """Return the reason two member names share a folded key."""
    # Lexical aliases such as ``a//b`` and ``a/b`` name the same destination
    # even though their raw spellings differ.
    if _member_parts(earlier) == _member_parts(name):
        return _DUPLICATE_NAME
    return _CASE_COLLISION


@dc.dataclass(slots=True)
class _LayoutIndex:
    """Track file and directory identities across archive members."""

    files: dict[str, str] = dc.field(default_factory=dict)
    directories: dict[str, str] = dc.field(default_factory=dict)
    explicit_directories: set[str] = dc.field(default_factory=set)

    def register_file(self, *, parts: tuple[str, ...], name: str) -> None:
        """Register a file member and the directories its path implies."""
        key = _folded_key(parts)
        self._require_file_slot(key, name)
        for index in range(1, len(parts)):
            parent_key = _folded_key(parts[:index])
            earlier = self.files.get(parent_key)
            if earlier is not None:
                _reject_collision(name, earlier, _FILE_AS_DIRECTORY)
            self.directories.setdefault(parent_key, name)
        self.files[key] = name

    def register_directory(self, *, parts: tuple[str, ...], name: str) -> None:
        """Register a directory record and every ancestor it implies."""
        if not parts:
            # The root record names the output directory itself.
            self._mark_explicit("", name)
            self.directories.setdefault("", name)
            return
        for index in range(1, len(parts) + 1):
            key = _folded_key(parts[:index])
            earlier = self.files.get(key)
            if earlier is not None:
                _reject_collision(name, earlier, _DIRECTORY_REPLACES_FILE)
            if index == len(parts):
                self._mark_explicit(key, name)
            self.directories.setdefault(key, name)

    def _require_file_slot(self, key: str, name: str) -> None:
        """Reject a file member whose path already names a file or directory."""
        earlier = self.files.get(key)
        if earlier is not None:
            _reject_collision(name, earlier, _collision_reason(earlier, name))
        earlier = self.directories.get(key)
        if earlier is not None:
            _reject_collision(name, earlier, _FILE_REPLACES_DIRECTORY)

    def _mark_explicit(self, key: str, name: str) -> None:
        """Reject a duplicate directory record, allowing an implied directory."""
        if key in self.explicit_directories:
            earlier = self.directories[key]
            _reject_collision(name, earlier, _collision_reason(earlier, name))
        self.explicit_directories.add(key)


def plan_member_destinations(
    *,
    output_dir: pth.Path,
    member_names: cabc.Iterable[str],
) -> tuple[MemberDestination, ...]:
    """Return the file destinations in an archive, rejecting ambiguity.

    Parameters
    ----------
    output_dir : pathlib.Path
        Absolute output root; returned destinations are joined lexically to it.
    member_names : collections.abc.Iterable[str]
        Member names in archive order, including directory records.

    Returns
    -------
    tuple[MemberDestination, ...]
        File members in archive order.

    Raises
    ------
    ValueError
        If a member escapes *output_dir*, duplicates an earlier name, differs
        from an earlier name by case, or conflicts with an earlier member over
        whether a path is a file or a directory.
    """  # ruff: ignore[docstring-extraneous-exception] - the public extractor surfaces this contract.
    index = _LayoutIndex()
    planned: list[MemberDestination] = []
    for name in member_names:
        parts = _member_parts(name)
        if _is_directory_name(name):
            index.register_directory(parts=parts, name=name)
            continue
        if not parts:
            # A file record with no path components would name the output
            # directory itself.
            _reject_escape(name)
        index.register_file(parts=parts, name=name)
        planned.append(
            MemberDestination(
                archive_name=name,
                destination=output_dir.joinpath(*parts),
            )
        )
    return tuple(planned)
