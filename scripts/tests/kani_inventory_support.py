"""Shared document builders for the Kani inventory tests.

The comparison tests and the validation tests both need a well-formed
version-1 document. Keeping the builder in one support module stops the two
test modules from drifting or growing their own copies.
"""

from __future__ import annotations

import json
import typing as typ

from scripts import check_kani_inventory

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

__all__ = ("build_document", "run_checker", "write_inventory")


def build_document(identities: cabc.Sequence[str]) -> dict[str, object]:
    """Build a version-1 inventory document from package-qualified names."""
    packages: dict[str, list[dict[str, object]]] = {}
    for identity in identities:
        package, _, harness = identity.partition("::")
        packages.setdefault(package, []).append({
            "package": package,
            "target": package.replace("-", "_"),
            "target_kind": "lib",
            "harness": harness,
            "source": "src/proofs.rs",
            "line": 1,
            "conditional": False,
            "attributes": ["kani::proof"],
        })
    return {
        "schema": 1,
        "packages": [
            {"package": package, "harnesses": entries}
            for package, entries in packages.items()
        ],
    }


def write_inventory(path: Path, identities: cabc.Sequence[str]) -> None:
    """Write a version-1 document carrying ``identities``."""
    path.write_text(
        json.dumps(build_document(identities), indent=2),
        encoding="utf-8",
    )


def run_checker(
    tmp_path: Path,
    *,
    expected: cabc.Sequence[str],
    actual: cabc.Sequence[str],
) -> int:
    """Write one pair of files and run the checker over them."""
    expected_path = tmp_path / "HARNESSES"
    inventory_path = tmp_path / "inventory.json"
    expected_path.write_text("\n".join(expected) + "\n", encoding="utf-8")
    write_inventory(inventory_path, actual)
    return check_kani_inventory.main(inventory_path, expected_path)
