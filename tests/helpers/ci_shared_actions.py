"""Shared-action pin predicates for the workflow contracts.

A Dependabot bump moves the shared-action SHA, so the contracts assert the
shape of a pinned reference rather than the value. Keeping the predicate beside
the runner manifests, rather than inside ``ci_runners``, keeps that module
within its line limit.
"""

from __future__ import annotations

import re
import typing as typ

#: Asserted by shape, never by value: a Dependabot bump moves the SHA.
SHARED_ACTIONS_PREFIX: typ.Final = "leynos/shared-actions/.github/actions/"
_FULL_SHA = re.compile(r"[0-9a-f]{40}")


def uses_shared_action(uses: object, action: str) -> bool:
    """Report whether ``uses`` pins a shared action to a full commit SHA.

    Returns
    -------
    bool
        ``True`` for ``leynos/shared-actions/.github/actions/<action>@<40 hex>``.
    """
    prefix = f"{SHARED_ACTIONS_PREFIX}{action}@"
    return (
        isinstance(uses, str)
        and uses.startswith(prefix)
        and _FULL_SHA.fullmatch(uses.removeprefix(prefix)) is not None
    )
