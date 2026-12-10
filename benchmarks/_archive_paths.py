"""Containment checks for benchmark artefact member paths.

Archive names are attacker-controlled, so every member must resolve strictly
inside the output root. Concurrent swaps of the output tree are a different
threat and remain tracked in issue #787.
"""

from __future__ import annotations

import typing as typ

if typ.TYPE_CHECKING:
    import pathlib as pth


def artefact_member_path(*, output_dir: pth.Path, archive_name: str) -> pth.Path:
    """Return the normalized extraction path for an archive file member.

    Parameters
    ----------
    output_dir : pathlib.Path
        Output root the member must stay inside.
    archive_name : str
        Member name recorded in the archive.

    Returns
    -------
    pathlib.Path
        Resolved destination path for the member.

    Raises
    ------
    ValueError
        If the member resolves outside *output_dir* or names the root itself.
    """
    destination = (output_dir / archive_name).resolve()
    output_root = output_dir.resolve()
    # A member must name a file strictly inside the output directory; a name
    # that resolves to the directory itself would open it for writing.
    if output_root not in destination.parents:
        msg = f"archive member path escapes output directory: {archive_name!r}"
        raise ValueError(msg)
    return destination


def require_directory_contained(
    *,
    output_dir: pth.Path,
    archive_name: str,
) -> None:
    """Reject a directory member that resolves outside the output directory.

    The output root itself is accepted so a legitimate ``./`` record does not
    fail an otherwise valid archive.

    Raises
    ------
    ValueError
        If the member resolves outside *output_dir*.
    """
    destination = (output_dir / archive_name).resolve()
    output_root = output_dir.resolve()
    if destination != output_root and output_root not in destination.parents:
        msg = f"archive member path escapes output directory: {archive_name!r}"
        raise ValueError(msg)
