"""Guard the reviewed Kani inventory against the proof sources.

Two independent facts make ``tools/kani/HARNESSES`` a coverage contract:

- the reviewed list must name every proof declared in the three ``cfg(kani)``
  modules, resolved through the ``#[path]`` declarations that register them;
- the version-1 inventory printed by ``prover-tools kani harnesses list`` must
  match that list as a multiset.

The first is checked here by reading the Rust source, because the pinned
discovery tool is not available to the ordinary Python suite. The second is
checked by ``scripts/check_kani_inventory.py`` at the start of
``make boundary-kani``, and its comparison rules are exercised here.
"""

from __future__ import annotations

import dataclasses as dc
import re
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scripts import check_kani_inventory
from scripts.check_kani_inventory import (
    InventoryError,
    compare_identities,
    read_expected_identities,
)
from scripts.tests.kani_inventory_support import run_checker, write_inventory

ROOT = Path(__file__).resolve().parents[2]
HARNESSES = ROOT / "tools/kani/HARNESSES"

#: Crate roots whose modules may register proof files.
CRATE_ROOTS = (
    ("cuprum-native-io", ROOT / "rust/cuprum-native-io/src/lib.rs"),
    ("cuprum-streams", ROOT / "rust/cuprum-streams/src/lib.rs"),
)

#: The reviewed proof modules, relative to the repository root.
PROOF_FILES = frozenset({
    Path("rust/cuprum-native-io/src/fd_ownership_kani_proofs.rs"),
    Path("rust/cuprum-native-io/src/kani_proofs.rs"),
    Path("rust/cuprum-streams/src/pump_machine_kani_proofs.rs"),
})

PROOF_FUNCTION = re.compile(
    r"#\[kani::proof\]\s*(?:#\[[^\]]*\]\s*)*"
    r"fn\s+([A-Za-z_][A-Za-z0-9_]*)"
)
MODULE_DECLARATION = re.compile(
    r"(?P<attributes>(?:#\[[^\]]*\]\s*)*)"
    r"(?:pub(?:\s*\([^)]*\))?\s+)?"
    r"mod\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*;"
)
PATH_ATTRIBUTE = re.compile(r'#\[path\s*=\s*"([^"]+)"\]')
BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


def test_reviewed_inventory_matches_the_proof_sources() -> None:
    """The reviewed list must name every proof the three modules declare."""
    expected = read_expected_identities(HARNESSES)
    assert len(expected) == 13, (
        "the reviewed inventory must keep all 13 package-qualified proofs; "
        f"found {len(expected)}"
    )
    assert tuple(sorted(expected)) == _source_identities(), (
        "tools/kani/HARNESSES must name every proof declared in the three "
        "cfg(kani) modules; regenerate it from "
        "`prover-tools kani harnesses list` and review any change"
    )


def test_module_scan_visits_a_shared_file_for_each_crate(tmp_path: Path) -> None:
    """A file registered by both crates must be scanned under each package."""
    shared = tmp_path / "shared.rs"
    shared.write_text("#[kani::proof]\nfn shared_proof() {}\n", encoding="utf-8")
    roots = []
    for name in ("alpha", "beta"):
        crate = tmp_path / name
        crate.mkdir()
        root = crate / "lib.rs"
        root.write_text('#[path = "../shared.rs"]\nmod shared;\n', encoding="utf-8")
        roots.append((name, root))
    found = {name: _scan_crate(name, root) for name, root in roots}
    shared = shared.resolve()
    assert shared in found["alpha"], "the first crate must record the shared proof"
    assert shared in found["beta"], "the second crate must rescan the shared file"


def test_matching_inventory_succeeds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A document naming the reviewed identities passes."""
    identities = ("cuprum-native-io::kani_proofs::one", "cuprum-streams::two")
    code = run_checker(tmp_path, expected=identities, actual=identities)
    captured = capsys.readouterr()
    assert code == 0, f"matching inventory failed: {captured.err}"
    assert "matches 2 reviewed harness identities" in captured.out, (
        f"success must report the compared count, got {captured.out!r}"
    )


def test_cyclopts_entry_point_parses_the_documented_flags(tmp_path: Path) -> None:
    """The Makefile's --inventory and --expected flags reach the command."""
    expected = tmp_path / "HARNESSES"
    inventory = tmp_path / "inventory.json"
    identities = ("p::a", "p::b")
    expected.write_text("\n".join(identities) + "\n", encoding="utf-8")
    write_inventory(inventory, identities)
    code = check_kani_inventory.app(
        tokens=[
            "--inventory",
            str(inventory),
            "--expected",
            str(expected),
        ],
        result_action="return_value",
    )
    assert code == 0, f"the documented CLI flags must parse, got {code!r}"


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            (
                ("p::present", "p::absent"),
                ("p::present",),
                ("missing from inventory: p::absent",),
            ),
            id="missing",
        ),
        pytest.param(
            (
                ("p::proof", "p::proof"),
                ("p::proof", "p::proof"),
                ("duplicate reviewed identity: p::proof (2 occurrences)",),
            ),
            id="duplicate-reviewed",
        ),
        pytest.param(
            (
                ("p::proof",),
                ("p::proof", "p::proof"),
                ("duplicate inventory identity: p::proof (2 occurrences)",),
            ),
            id="duplicate-inventory",
        ),
        pytest.param(
            (
                ("p::present",),
                ("p::present", "p::unreviewed"),
                ("unexpected in inventory: p::unreviewed",),
            ),
            id="unexpected",
        ),
        pytest.param(
            (
                ("p::before",),
                ("p::after",),
                (
                    "missing from inventory: p::before",
                    "unexpected in inventory: p::after",
                ),
            ),
            id="substitution",
        ),
    ],
)
def test_inventory_problems_are_named(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    case: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]],
) -> None:
    """Every mismatch fails and names each missing, duplicate or unexpected id."""
    expected, actual, messages = case
    code = run_checker(tmp_path, expected=expected, actual=actual)
    captured = capsys.readouterr()
    assert code == 1, f"the mismatch must fail the check: {expected!r} vs {actual!r}"
    for message in messages:
        assert message in captured.err, f"the failure must name {message!r}"


def test_malformed_json_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Unreadable JSON must fail rather than compare an empty inventory."""
    expected = tmp_path / "HARNESSES"
    inventory = tmp_path / "inventory.json"
    expected.write_text("p::proof\n", encoding="utf-8")
    inventory.write_text("{not json", encoding="utf-8")
    code = check_kani_inventory.main(inventory, expected)
    assert code == 1, "malformed JSON must fail the check"
    assert "not a readable inventory document" in capsys.readouterr().err, (
        "the failure must say the document could not be read"
    )


def test_an_unqualified_reviewed_line_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A reviewed line without a package separator cannot select a proof."""
    expected = tmp_path / "HARNESSES"
    inventory = tmp_path / "inventory.json"
    expected.write_text("proof\n", encoding="utf-8")
    write_inventory(inventory, ("p::proof",))
    code = check_kani_inventory.main(inventory, expected)
    assert code == 1, "an unqualified reviewed identity must fail the check"
    assert "is not a package-qualified identity" in capsys.readouterr().err, (
        "the failure must say why the reviewed line is invalid"
    )


def test_a_wrong_schema_is_refused(tmp_path: Path) -> None:
    """A document with another schema version must not be compared."""
    document = {"schema": 2, "packages": []}
    with pytest.raises(InventoryError, match="has schema 2"):
        check_kani_inventory.inventory_identities(document, source="test")


_IDENTITIES = ("p::a", "p::b", "q::c")


@given(
    st.lists(st.sampled_from(_IDENTITIES), max_size=4),
    st.lists(st.sampled_from(_IDENTITIES), max_size=4),
)
def test_compare_identities_matches_multiset_semantics(
    expected: list[str], actual: list[str]
) -> None:
    """Succeed exactly for equal multisets that repeat no identity."""
    problems = compare_identities(expected, actual)
    expected_counts = Counter(expected)
    should_pass = expected_counts == Counter(actual) and all(
        count == 1 for count in expected_counts.values()
    )
    assert (not problems) == should_pass, (
        f"comparison disagreed with multiset semantics for {expected!r} "
        f"and {actual!r}: {problems!r}"
    )
    assert problems == compare_identities(
        list(reversed(expected)), list(reversed(actual))
    ), "the problem list must not depend on input order"


def _source_identities() -> tuple[str, ...]:
    """Return the identities declared by the registered proof modules."""
    modules = _proof_modules()
    relative = {path.relative_to(ROOT) for _package, path in modules}
    assert relative == PROOF_FILES, (
        "the proof-module scan must reach exactly the three reviewed modules; "
        f"found {sorted(str(path) for path in relative)}"
    )
    identities: list[str] = []
    for (package, path), prefix in modules.items():
        source = _strip_comments(path.read_text(encoding="utf-8"))
        identities.extend(
            check_kani_inventory.IDENTITY_SEPARATOR.join((package, *prefix, name))
            for name in PROOF_FUNCTION.findall(source)
        )
    return tuple(sorted(identities))


def _proof_modules() -> dict[tuple[str, Path], tuple[str, ...]]:
    """Resolve every proof module, keeping package-qualified results."""
    found: dict[tuple[str, Path], tuple[str, ...]] = {}
    for package, root in CRATE_ROOTS:
        for path, prefix in _scan_crate(package, root).items():
            found[package, path] = prefix
    return found


def _scan_crate(package: str, root: Path) -> dict[Path, tuple[str, ...]]:
    """Scan one crate with its own visited-file set."""
    scan = _ModuleScan()
    scan.walk(_ModuleContext(package, root.resolve(), ()))
    return scan.found


@dc.dataclass(frozen=True, slots=True)
class _ModuleContext:
    """One module file and the package-qualified path that reaches it."""

    package: str
    source: Path
    prefix: tuple[str, ...]


@dc.dataclass(slots=True)
class _ModuleScan:
    """Accumulate proof modules and visited files during the recursive scan."""

    found: dict[Path, tuple[str, ...]] = dc.field(default_factory=dict)
    seen: set[Path] = dc.field(default_factory=set)

    def walk(self, context: _ModuleContext) -> None:
        """Record proof files and recurse through their module declarations."""
        source = context.source
        if source in self.seen:
            return
        self.seen.add(source)
        text = _strip_comments(source.read_text(encoding="utf-8"))
        if "#[kani::proof]" in text:
            self.found[source] = context.prefix
        for match in MODULE_DECLARATION.finditer(text):
            path_attribute = PATH_ATTRIBUTE.search(match.group("attributes"))
            child = _module_path(
                source,
                match.group("name"),
                path_attribute.group(1) if path_attribute else None,
            )
            self.walk(
                _ModuleContext(
                    context.package,
                    child,
                    (*context.prefix, match.group("name")),
                )
            )


def _module_path(declaring: Path, name: str, path_attribute: str | None) -> Path:
    """Resolve one module declaration to the file it registers."""
    if path_attribute is not None:
        candidate = (declaring.parent / path_attribute).resolve()
        assert candidate.is_file(), (
            f"{declaring} registers missing module file {path_attribute!r}"
        )
        return candidate
    if declaring.name in {"lib.rs", "main.rs", "mod.rs"}:
        candidates = (
            declaring.parent / f"{name}.rs",
            declaring.parent / name / "mod.rs",
        )
    else:
        stem = declaring.with_suffix("")
        candidates = (stem / f"{name}.rs", stem / name / "mod.rs")
    existing = [candidate for candidate in candidates if candidate.is_file()]
    assert len(existing) == 1, (
        f"{declaring} declares module {name!r} with {len(existing)} candidate "
        f"files: {[str(path) for path in candidates]}"
    )
    return existing[0].resolve()


def _strip_comments(source: str) -> str:
    """Remove block and line comments before scanning declarations."""
    without_blocks = BLOCK_COMMENT.sub("", source)
    return "\n".join(line.split("//", 1)[0] for line in without_blocks.splitlines())
