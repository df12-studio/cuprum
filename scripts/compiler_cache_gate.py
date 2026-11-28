"""Evaluate the compiler-cache adoption gate for one family.

The gate compares a family's paired saving with its five per cent floor and the
transfer it replaces, and requires matched test fidelity, branch protection,
and a verified non-positive incremental cost. Console inputs are read here and
turned into the decision terms; the summary module only assembles the report.
"""

from __future__ import annotations

import math
import typing as typ

from scripts import compiler_cache_cost as cost_reader
from scripts import compiler_cache_validation as validation

if typ.TYPE_CHECKING:
    import collections.abc as cabc


PAIRS_REQUIRED = 5
MINIMUM_FRACTION = 0.05


def evaluate(
    families: cabc.Sequence[cabc.Mapping[str, object]],
    console: cabc.Mapping[str, object] | None,
) -> dict[str, object]:
    """Evaluate the predeclared gate for every family with observations.

    A family is adopted only with at least five pairs, a median saving that
    beats the transfer it replaces and is at least five per cent of the
    control's whole-job time, matched test fidelity, branch protection still
    on, and non-positive incremental paid cost. Anything the console does not
    establish stays unknown, which cannot satisfy the gate.

    Returns
    -------
    dict[str, object]
        The required pair count and one decision per family with observations.
    """
    protected = console is not None and console.get("branch_protection") == "enabled"
    decisions = [_decision(family, console, protected=protected) for family in families]
    return {"pairs_required": PAIRS_REQUIRED, "decisions": decisions}


class Adoption(typ.NamedTuple):
    """The three conditions beyond a worthwhile, sufficient saving."""

    fidelity_matched: bool
    protected: bool
    incremental: float | None


class ConsoleFacts(typ.NamedTuple):
    """The console terms the gate consumes."""

    verified: bool
    fidelity_matched: bool
    incremental: float | None


def _console_facts(console: cabc.Mapping[str, object] | None) -> ConsoleFacts:
    """Read the console's gate terms as reported, without promoting them."""
    return ConsoleFacts(
        verified=console is not None and console.get("billing_rounding") == "verified",
        fidelity_matched=(
            console is not None and console.get("test_fidelity") == "matched"
        ),
        incremental=cost_reader.console_number(
            console, "incremental_cost_seconds", signed=True
        ),
    )


def _adoption(facts: ConsoleFacts, *, protected: bool) -> Adoption:
    """Return the gate's adoption terms; an unverified cost is not evidence."""
    return Adoption(
        fidelity_matched=facts.fidelity_matched,
        protected=protected,
        incremental=facts.incremental if facts.verified else None,
    )


def _verdict(*, enough: bool, worth_it: bool | None, adoption: Adoption) -> str:
    """Decide one family's verdict from its gate inputs.

    A missing threshold input is not evidence that the saving is
    insufficient, so it cannot produce ``reject``; only a known saving below
    a known threshold does.

    Returns
    -------
    str
        ``adopt`` when every gate term holds, ``reject`` when known evidence
        shows no worthwhile saving, and ``insufficient-evidence`` otherwise.
    """
    if not enough or worth_it is None:
        return "insufficient-evidence"
    if not worth_it:
        return "reject"
    unpaid = adoption.incremental is not None and adoption.incremental <= 0
    adoptable = adoption.fidelity_matched and adoption.protected
    if adoptable and unpaid:
        return "adopt"
    return "insufficient-evidence"


def _worth_it(
    saving: float | None, floor: float | None, transfer: float | None
) -> bool | None:
    """Report whether a saving clears both documented thresholds.

    The gate accepts a saving at least as large as the five per cent floor and
    strictly larger than the transfer it replaces, so the two are checked
    separately rather than against their maximum.

    Returns
    -------
    bool | None
        The comparison, or ``None`` when any input is unknown.
    """
    if saving is None or floor is None:
        return None
    if transfer is None:
        return None
    return saving >= floor and saving > transfer


def _minimum_worthwhile(floor: float | None, transfer: float | None) -> float | None:
    """Return the larger of the five per cent floor and the transfer it replaces.

    Returns
    -------
    float | None
        The saving a family must beat, or ``None`` when either input is
        unknown, which cannot satisfy the gate.
    """
    if floor is None or transfer is None:
        return None
    return max(floor, transfer)


def _break_even(
    population: float | None, transfer: float | None, saving: float | None
) -> int | None:
    """Return the consumers needed to repay the population and transfer.

    Returns
    -------
    int | None
        The ceiling of the cost divided by the per-consumer saving, or
        ``None`` when an input is unknown or the saving is not positive.
    """
    known = population is not None and transfer is not None and saving is not None
    if not known or saving <= 0:
        return None
    # Finite operands can still sum to infinity; `math.ceil` would raise
    # `OverflowError`, which is not an `InvalidEvidenceError`.
    ratio = (population + transfer) / saving
    if not math.isfinite(ratio):
        return None
    return math.ceil(ratio)


class Measurements(typ.NamedTuple):
    """The family-level values the gate compares."""

    saving: float | None
    occupancy: float | None
    transfer: float | None
    floor: float | None
    minimum: float | None


def _measurements(family: cabc.Mapping[str, object]) -> Measurements:
    """Read and derive one family's gate measurements.

    Returns
    -------
    Measurements
        The median saving, control occupancy, transfer, five per cent floor,
        and the larger threshold the family must beat.
    """
    saving = validation.number_or_none(family["median_saving_seconds"])
    occupancy = validation.number_or_none(family["median_control_seconds"])
    transfer = validation.number_or_none(family["median_transfer_seconds"])
    floor = round(MINIMUM_FRACTION * occupancy, 3) if occupancy is not None else None
    return Measurements(
        saving, occupancy, transfer, floor, _minimum_worthwhile(floor, transfer)
    )


def _decision(
    family: cabc.Mapping[str, object],
    console: cabc.Mapping[str, object] | None,
    *,
    protected: bool,
) -> dict[str, object]:
    """Evaluate the gate for one family.

    Returns
    -------
    dict[str, object]
        The family's saving, its five per cent floor, the transfer it
        replaces, the console's incremental cost and break-even consumers, and
        the verdict.
    """
    context = DecisionContext(
        family=family,
        measured=_measurements(family),
        facts=_console_facts(console),
        protected=protected,
    )
    return _decision_row(context, _decision_terms(context, console))


class DecisionContext(typ.NamedTuple):
    """The family, its measurements, console facts, and protection state."""

    family: cabc.Mapping[str, object]
    measured: Measurements
    facts: ConsoleFacts
    protected: bool


class DecisionTerms(typ.NamedTuple):
    """The policy terms one family's verdict is decided from."""

    enough: bool
    worth_it: bool | None
    break_even: int | None
    adoption: Adoption


def _decision_terms(
    context: DecisionContext, console: cabc.Mapping[str, object] | None
) -> DecisionTerms:
    """Decide the gate's policy terms for one family."""
    measured = context.measured
    terms = DecisionTerms(
        enough=int(typ.cast("int", context.family["pairs"])) >= PAIRS_REQUIRED,
        worth_it=_worth_it(measured.saving, measured.floor, measured.transfer),
        break_even=None,
        adoption=_adoption(context.facts, protected=context.protected),
    )
    if context.facts.verified:
        terms = terms._replace(
            break_even=_break_even(
                cost_reader.console_number(console, "initial_population_seconds"),
                measured.transfer,
                measured.saving,
            )
        )
    return terms


def _decision_row(context: DecisionContext, terms: DecisionTerms) -> dict[str, object]:
    """Render one family's decision row from its policy terms."""
    measured = context.measured
    return {
        "family": context.family["family"],
        "pairs": context.family["pairs"],
        "median_saving_seconds": measured.saving,
        "control_occupancy_seconds": measured.occupancy,
        "five_percent_floor_seconds": measured.floor,
        "save_restore_seconds": measured.transfer,
        "minimum_worthwhile_seconds": measured.minimum,
        "incremental_cost_seconds": context.facts.incremental,
        "break_even_consumers": terms.break_even,
        "branch_protection": "enabled" if context.protected else "unknown",
        "verdict": _verdict(
            enough=terms.enough, worth_it=terms.worth_it, adoption=terms.adoption
        ),
    }
