"""Expanded-size and member-count ceilings for artefact extraction.

The HTTP layer bounds compressed bytes only; these limits bound the expanded
output that the streaming reader may produce, both per member and across the
whole archive.
"""

from __future__ import annotations

import dataclasses as dc

# GitHub caps the compressed artefact download at 64 MiB. A benchmark baseline
# is a handful of small JSON files, so the expanded budget stays deliberately
# modest: one member may reach the compressed cap, the whole archive may reach
# four times that, and an archive may declare at most 1024 entries.
_MAX_EXPANDED_MEMBER_BYTES = 64 * 1024 * 1024
_MAX_EXPANDED_ARCHIVE_BYTES = 4 * _MAX_EXPANDED_MEMBER_BYTES
_MAX_ARCHIVE_MEMBERS = 1024


@dc.dataclass(frozen=True, slots=True)
class ArchiveLimits:
    """Expanded-size and member-count ceilings for artefact extraction.

    Attributes
    ----------
    max_member_bytes : int
        Largest expanded size permitted for a single archive member, in bytes.
    max_total_bytes : int
        Largest total expanded size permitted across the archive, in bytes.
    max_members : int
        Largest number of archive entries permitted.

    Examples
    --------
    >>> import io
    >>> import pathlib
    >>> import tempfile
    >>> import zipfile
    >>> from benchmarks._artefact_archive import extract_artefact_archive
    >>> buffer = io.BytesIO()
    >>> with zipfile.ZipFile(buffer, "w") as archive:
    ...     _ = archive.writestr("baseline.json", "{}")
    >>> with tempfile.TemporaryDirectory() as tmp:
    ...     extracted = extract_artefact_archive(
    ...         archive_bytes=buffer.getvalue(),
    ...         output_dir=pathlib.Path(tmp),
    ...         limits=ArchiveLimits(max_member_bytes=1024, max_members=4),
    ...     )
    >>> [path.name for path in extracted]
    ['baseline.json']
    """

    max_member_bytes: int = _MAX_EXPANDED_MEMBER_BYTES
    max_total_bytes: int = _MAX_EXPANDED_ARCHIVE_BYTES
    max_members: int = _MAX_ARCHIVE_MEMBERS
