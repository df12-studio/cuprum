"""Exercise every validation branch of the version-1 inventory reader.

Each case builds the smallest document that reaches one rejection branch.
Removing that branch leaves the case failing, so the test fails for a
plausible incorrect implementation rather than only exercising the happy path.
"""

from __future__ import annotations

import pytest

from scripts import check_kani_inventory
from scripts.check_kani_inventory import InventoryError
from scripts.tests.kani_inventory_support import build_document


def test_a_valid_document_yields_its_identities() -> None:
    """A well-formed document returns every package-qualified identity."""
    document = build_document(("p::a", "q::b"))
    assert check_kani_inventory.inventory_identities(document, source="test") == (
        "p::a",
        "q::b",
    ), "the builder and reader must agree on a valid document"


@pytest.mark.parametrize(
    ("document", "message"),
    [
        pytest.param(
            {"schema": True, "packages": []},
            "has schema True",
            id="boolean-schema",
        ),
        pytest.param(
            {"schema": 1, "packages": []},
            "declares no packages",
            id="empty-packages",
        ),
        pytest.param(
            {"schema": 1, "packages": [{"package": "p", "harnesses": []}]},
            "declares no harnesses",
            id="empty-harnesses",
        ),
        pytest.param(
            {"schema": 1, "packages": ["not an object"]},
            "is not an object",
            id="package-not-an-object",
        ),
        pytest.param(
            {
                "schema": 1,
                "packages": [
                    {"package": "", "harnesses": [{"package": "", "harness": "h"}]}
                ],
            },
            "is not a non-empty string",
            id="empty-package-name",
        ),
        pytest.param(
            {
                "schema": 1,
                "packages": [{"package": "p", "harnesses": ["not an object"]}],
            },
            "is not an object",
            id="harness-not-an-object",
        ),
        pytest.param(
            {
                "schema": 1,
                "packages": [
                    {"package": "p", "harnesses": [{"package": "q", "harness": "h"}]}
                ],
            },
            "names package",
            id="harness-package-mismatch",
        ),
        pytest.param(
            {
                "schema": 1,
                "packages": [
                    {"package": "p", "harnesses": [{"package": "p", "harness": ""}]}
                ],
            },
            "is not a non-empty string",
            id="empty-harness-name",
        ),
    ],
)
def test_invalid_documents_are_refused(
    document: dict[str, object], message: str
) -> None:
    """Each malformed document is refused with the branch's own message."""
    with pytest.raises(InventoryError, match=message):
        check_kani_inventory.inventory_identities(document, source="test")
