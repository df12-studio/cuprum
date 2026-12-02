"""Compare discovered Kani harness identities with the reviewed inventory.

``prover-tools kani harnesses list`` reports the proofs a supervised run will
execute. ``tools/kani/HARNESSES`` records the reviewed identity set, so a
discovery change that drops, renames, duplicates, or adds a proof fails this
check instead of silently changing proof coverage.

The comparison is a multiset comparison. A duplicate identity is always a
failure, even when both files repeat it the same number of times, because an
inventory that names one proof twice cannot account for the second occurrence.
"""

from __future__ import annotations

import json
import sys
import typing as typ
from collections import Counter
from pathlib import Path

from cyclopts import App, Parameter

if typ.TYPE_CHECKING:
    import collections.abc as cabc

#: Schema version this checker understands.
EXPECTED_SCHEMA = 1

#: Separates a Cargo package from its fully qualified harness name.
IDENTITY_SEPARATOR = "::"

#: A package-qualified identity needs at least a package and a harness.
MINIMUM_IDENTITY_PARTS = 2

#: Repository root, so the default reviewed inventory works from any cwd.
_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]

#: Default reviewed inventory.
DEFAULT_EXPECTED = _REPOSITORY_ROOT / "tools/kani/HARNESSES"

#: Command-line application for the inventory check.
app = App()


class InventoryError(ValueError):
    """A reviewed list or inventory document that cannot be compared."""


def read_expected_identities(path: Path) -> tuple[str, ...]:
    """Read reviewed identities, ignoring blank lines and comments.

    Parameters
    ----------
    path : Path
        File holding one package-qualified identity per line.

    Returns
    -------
    tuple[str, ...]
        Identities in file order, including any duplicate lines.

    Raises
    ------
    InventoryError
        The file cannot be read, records no identities, or carries a line that
        is not package-qualified.
    """
    identities = _identities_from_text(_read_text(path), path)
    if not identities:
        msg = f"{path} records no harness identities"
        raise InventoryError(msg)
    return identities


def _read_text(path: Path) -> str:
    """Read a reviewed list, retaining its path on failure."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        msg = f"{path} is not readable: {error}"
        raise InventoryError(msg) from error


def _identities_from_text(text: str, path: Path) -> tuple[str, ...]:
    """Return every reviewed identity line, validating its shape."""
    identities: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        identity = _reviewed_identity(line, path, number)
        if identity is not None:
            identities.append(identity)
    return tuple(identities)


def _reviewed_identity(line: str, path: Path, number: int) -> str | None:
    """Return one reviewed identity, or None for a blank or comment line."""
    identity = line.strip()
    if not identity or identity.startswith("#"):
        return None
    parts = identity.split(IDENTITY_SEPARATOR)
    if len(parts) < MINIMUM_IDENTITY_PARTS or not all(parts):
        msg = f"{path}:{number} is not a package-qualified identity: {identity!r}"
        raise InventoryError(msg)
    return identity


def read_inventory_identities(path: Path) -> tuple[str, ...]:
    """Read identities from a version-1 inventory document.

    Parameters
    ----------
    path : Path
        JSON document printed by ``prover-tools kani harnesses list``.

    Returns
    -------
    tuple[str, ...]
        Package-qualified identities in document order.

    Raises
    ------
    InventoryError
        The document cannot be read or does not match the version-1 shape.
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as error:
        msg = f"{path} is not a readable inventory document: {error}"
        raise InventoryError(msg) from error
    return inventory_identities(document, source=str(path))


def inventory_identities(
    document: object, *, source: str = "the inventory"
) -> tuple[str, ...]:
    """Validate a version-1 inventory document and return its identities.

    Parameters
    ----------
    document : object
        Parsed JSON value.
    source : str
        Description used in failure messages, normally the document path.

    Returns
    -------
    tuple[str, ...]
        Package-qualified identities in document order.

    Raises
    ------
    InventoryError
        The schema, a package, or a harness entry is malformed.
    """
    root = _object(document, source)
    schema = root.get("schema")
    if isinstance(schema, bool) or schema != EXPECTED_SCHEMA:
        msg = f"{source} has schema {schema!r}, not {EXPECTED_SCHEMA}"
        raise InventoryError(msg)
    packages = _packages(root, source)
    return tuple(
        f"{package}{IDENTITY_SEPARATOR}{harness}"
        for package, harnesses in packages
        for harness in harnesses
    )


def _packages(
    root: dict[str, object], source: str
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return each package's name and validated harness names."""
    entries = root.get("packages")
    if not isinstance(entries, list) or not entries:
        msg = f"{source} declares no packages"
        raise InventoryError(msg)
    return tuple(_package(entry, source) for entry in entries)


def _package(entry: object, source: str) -> tuple[str, tuple[str, ...]]:
    """Validate one package entry and return its name and harness names."""
    package = _object(entry, f"a package in {source}")
    name = _text(package.get("package"), f"a package name in {source}")
    harnesses = package.get("harnesses")
    if not isinstance(harnesses, list) or not harnesses:
        msg = f"package {name!r} in {source} declares no harnesses"
        raise InventoryError(msg)
    return name, tuple(_harness(item, name, source) for item in harnesses)


def _harness(item: object, package: str, source: str) -> str:
    """Validate one harness entry and return its fully qualified name."""
    harness = _object(item, f"a harness in {source}")
    owner = _text(harness.get("package"), f"a harness package in {source}")
    if owner != package:
        msg = f"a harness in package {package!r} names package {owner!r} in {source}"
        raise InventoryError(msg)
    return _text(harness.get("harness"), f"a harness name in {source}")


def compare_identities(
    expected: cabc.Sequence[str], actual: cabc.Sequence[str]
) -> tuple[str, ...]:
    """Return one problem line per missing, duplicate, or unexpected identity.

    Parameters
    ----------
    expected : Sequence[str]
        Reviewed identities, including any duplicates.
    actual : Sequence[str]
        Identities read from the discovered inventory.

    Returns
    -------
    tuple[str, ...]
        Human-readable problems in identity order, empty when the multisets
        agree and neither side repeats an identity.

    Examples
    --------
    >>> compare_identities(["p::a"], ["p::a"])
    ()
    >>> compare_identities(["p::a"], ["p::b"])
    ('missing from inventory: p::a', 'unexpected in inventory: p::b')
    """
    problems: list[str] = []
    expected_counts = Counter(expected)
    actual_counts = Counter(actual)
    for identity in sorted(expected_counts.keys() | actual_counts.keys()):
        expected_count = expected_counts[identity]
        actual_count = actual_counts[identity]
        if expected_count > 1:
            problems.append(
                f"duplicate reviewed identity: {identity} "
                f"({expected_count} occurrences)"
            )
        if actual_count > 1:
            problems.append(
                f"duplicate inventory identity: {identity} ({actual_count} occurrences)"
            )
        if expected_count > actual_count:
            problems.append(
                _surplus(
                    "missing from inventory",
                    identity,
                    expected_count - actual_count,
                )
            )
        elif actual_count > expected_count:
            problems.append(
                _surplus(
                    "unexpected in inventory",
                    identity,
                    actual_count - expected_count,
                )
            )
    return tuple(problems)


@app.default
def main(
    inventory: typ.Annotated[
        Path,
        Parameter(name="--inventory", help="version-1 JSON document to check"),
    ],
    expected: typ.Annotated[
        Path,
        Parameter(name="--expected", help="reviewed identity list"),
    ] = DEFAULT_EXPECTED,
) -> int:
    """Compare an inventory document with the reviewed identity list.

    Parameters
    ----------
    inventory : Path
        Version-1 JSON document printed by ``prover-tools kani harnesses
        list``.
    expected : Path
        File holding one package-qualified identity per line.

    Returns
    -------
    int
        Zero when the multisets match and neither side has a duplicate, one
        otherwise.
    """
    try:
        expected_identities = read_expected_identities(expected)
        actual = read_inventory_identities(inventory)
    except InventoryError as error:
        print(f"kani inventory check failed: {error}", file=sys.stderr)
        return 1
    problems = compare_identities(expected_identities, actual)
    if problems:
        print("kani inventory check failed:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(
        f"kani inventory matches {len(expected_identities)} reviewed harness identities"
    )
    return 0


def _surplus(label: str, identity: str, count: int) -> str:
    """Render one count difference with its occurrence count when repeated."""
    if count == 1:
        return f"{label}: {identity}"
    return f"{label}: {identity} ({count} occurrences)"


def _object(value: object, subject: str) -> dict[str, object]:
    """Require a JSON object."""
    if not isinstance(value, dict):
        msg = f"{subject} is not an object"
        raise InventoryError(msg)
    return typ.cast("dict[str, object]", value)


def _text(value: object, subject: str) -> str:
    """Require a non-empty JSON string."""
    if not isinstance(value, str) or not value:
        msg = f"{subject} is not a non-empty string"
        raise InventoryError(msg)
    return value


if __name__ == "__main__":
    raise SystemExit(app(result_action="return_value") or 0)
