"""Guard the boundary-kani recipe's supervised execution contract.

The target must discover the reviewed inventory, check it before proving, and
run every identity through the pinned supervisor. It must carry no make
error-ignore modifier, or a failed inventory check would be ignored and the
proofs would run against an unchecked selection.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.helpers.makefile import makeutil_document, recipe_tokens

MAKEFILE = Path(__file__).resolve().parents[1] / "Makefile"


def _raw_recipe_entries(target: str) -> list[str]:
    """Return every recipe entry for a target before modifier stripping."""
    document = makeutil_document()
    rules = document.get("rules")
    assert isinstance(rules, list), "the makeutil document must carry its rules"
    entries: list[str] = []
    for rule in rules:
        assert isinstance(rule, dict), "every makeutil rule must be a mapping"
        if target not in (rule.get("targets") or []):
            continue
        for entry in rule.get("recipes") or []:
            assert isinstance(entry, dict), "every recipe entry must be a mapping"
            text = entry.get("text", "")
            assert isinstance(text, str), "recipe text must be a string"
            entries.append(text)
    assert entries, f"the Makefile must declare a {target} recipe"
    return entries


def _recipe_text(target: str) -> str:
    """Read one target's recipe with continuations collapsed."""
    return "\n".join(
        re.sub(r"\\\n[ \t]*", " ", entry).removeprefix("@")
        for entry in _raw_recipe_entries(target)
    )


def _make_modifiers(entry: str) -> str:
    """Return the leading make modifier run (``@``, ``-``, ``+``)."""
    stripped = entry.lstrip()
    end = 0
    while end < len(stripped) and stripped[end] in "@-+":
        end += 1
    return stripped[:end]


def test_boundary_kani_runs_each_harness_through_the_supervisor() -> None:
    """The target must supervise every proof against one qualified install.

    A package-wide `cargo kani` invocation reports one result for many
    harnesses and loses the evidence of whichever harness was running when a
    runner disappeared. The target must therefore discover the reviewed
    inventory, check it, and run each identity through the pinned supervisor.
    """
    makefile = MAKEFILE.read_text(encoding="utf-8")
    assert "KANI_INSTALLATION ?= $(HOME)/.kani/kani-$(KANI_VERSION)" in makefile, (
        "the supervisor needs the release root that `cargo kani setup` fills"
    )
    tokens = recipe_tokens(_recipe_text("boundary-kani"))
    assert tokens.count("harnesses") == 2, (
        "the target must both list and run harnesses through the supervisor"
    )
    for required in (
        "$(KANI_INSTALLATION)",
        "$(KANI_HARNESS_INVENTORY)",
        "$(KANI_EVIDENCE_JSONL)",
        "$(KANI_REPORT)",
        "$(KANI_HARNESS_TIMEOUT)",
        "$(KANI_SAMPLE_INTERVAL)",
        "$(KANI_HEARTBEAT)",
        "$(KANI_WATCHDOG_MIB)",
        "$(KANI_EXPECTED_HARNESSES)",
        "scripts/check_kani_inventory.py",
    ):
        assert required in tokens, (
            f"the supervised route must pass {required} to the run"
        )
    assert "KANI_LIBRARY_PATH" not in tokens, (
        "the supervisor derives the release's library path itself"
    )
    checker_index = tokens.index("scripts/check_kani_inventory.py")
    supervisor_run = [
        index for index, word in enumerate(tokens) if word == "harnesses"
    ][1]
    assert checker_index < supervisor_run, (
        "the inventory must be checked before the supervisor runs the proofs"
    )


def test_boundary_kani_has_no_error_ignore_prefix() -> None:
    """A make error-ignore prefix must not hide a failed inventory check."""
    checker_entry = next(
        entry
        for entry in _raw_recipe_entries("boundary-kani")
        if "scripts/check_kani_inventory.py" in entry
    )
    assert "-" not in _make_modifiers(checker_entry), (
        "the inventory check must stop the recipe when it fails"
    )


@pytest.mark.parametrize(
    "entry",
    [
        "-@$(UV_RUN_ENV) uv run python scripts/check_kani_inventory.py",
        "@-$(UV_RUN_ENV) uv run python scripts/check_kani_inventory.py",
        "-$(UV_RUN_ENV) uv run python scripts/check_kani_inventory.py",
    ],
)
def test_error_ignore_modifiers_are_detected(entry: str) -> None:
    """Combined and single error-ignore modifier runs are both detected."""
    assert "-" in _make_modifiers(entry), (
        f"the parser must detect the error-ignore modifier in {entry!r}"
    )


@pytest.mark.parametrize(
    "entry",
    [
        "$(UV_RUN_ENV) uv run python scripts/check_kani_inventory.py",
        "@$(UV_RUN_ENV) uv run python scripts/check_kani_inventory.py",
        "+$(UV_RUN_ENV) uv run python scripts/check_kani_inventory.py",
    ],
)
def test_non_error_modifiers_are_accepted(entry: str) -> None:
    """Silent and always-run modifiers do not hide a failure."""
    assert "-" not in _make_modifiers(entry), (
        f"the parser must not reject the non-error modifier in {entry!r}"
    )
