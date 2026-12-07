"""Behavioural contract for the shared-action pin predicate.

``uses_shared_action`` is what every workflow contract uses to decide that a
step runs a shared action pinned to a full commit SHA. The contracts only prove
that real workflows pass it, so these cases hold the other half: what it
refuses.
"""

from __future__ import annotations

import pytest

from tests.helpers.ci_runners import SHARED_ACTIONS_PREFIX, uses_shared_action

_SHA = "0123456789abcdef0123456789abcdef01234567"
_ACTION = "generate-coverage"


@pytest.mark.parametrize(
    "uses",
    [
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}@{_SHA}",
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}@{'f' * 40}",
    ],
    ids=["mixed-digits", "all-letters"],
)
def test_a_full_sha_pin_of_the_named_action_is_accepted(uses: str) -> None:
    """Any 40-character commit SHA satisfies the shape, so a bump never fails."""
    assert uses_shared_action(uses, _ACTION)


@pytest.mark.parametrize(
    "uses",
    [
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}@v1",
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}@main",
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}@{_SHA[:39]}",
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}@{_SHA}0",
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}@{_SHA.upper()}",
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}@{_SHA[:39]}g",
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}",
        f"{SHARED_ACTIONS_PREFIX}other-action@{_SHA}",
        f"{SHARED_ACTIONS_PREFIX}{_ACTION}-extra@{_SHA}",
        f"someone/else/.github/actions/{_ACTION}@{_SHA}",
        None,
        42,
    ],
    ids=[
        "tag",
        "branch",
        "short-sha",
        "long-sha",
        "upper-case-sha",
        "non-hex-sha",
        "unpinned",
        "other-action",
        "name-with-suffix",
        "other-owner",
        "not-a-string",
        "not-a-string-int",
    ],
)
def test_anything_but_a_full_sha_pin_of_the_named_action_is_refused(
    uses: object,
) -> None:
    """Tags, branches, short or malformed SHAs and other actions are rejected."""
    assert not uses_shared_action(uses, _ACTION)
