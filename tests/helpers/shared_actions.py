"""Shape matching for the pinned shared-action references in workflows.

Dependabot bumps the commit SHA behind every ``leynos/shared-actions`` pin, so
contract tests assert the shape of a reference, never its value.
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
