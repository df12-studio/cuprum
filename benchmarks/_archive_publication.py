"""Publication of validated benchmark artefact members.

Members are staged inside the output directory and moved into place only after
every member has been validated. A validation or staging failure removes the
staging directory, so no partial output is published.
"""

from __future__ import annotations

import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


def publish_staged_outputs(outputs: cabc.Mapping[pth.Path, pth.Path]) -> None:
    """Move validated staged members to their destinations.

    Existing destinations are replaced. A failure while moving can leave a
    mixed output set; transactional publication is tracked in issue #785.

    Parameters
    ----------
    outputs : collections.abc.Mapping[pathlib.Path, pathlib.Path]
        Staged payload paths keyed by their final destinations.
    """
    # TODO(#785): prepare destination-local payloads and backups, roll back
    # every replaced destination on failure, and retain recovery manifests.
    # TODO(#787): contain each destination against concurrent symlink swaps.
    for destination, staged in outputs.items():
        destination.parent.mkdir(parents=True, exist_ok=True)
        staged.replace(destination)
