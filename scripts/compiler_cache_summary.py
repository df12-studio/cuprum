"""Turn compiler-cache records into the experiment's review artefact.

``scripts/compiler_cache_evidence.py`` writes one redacted JSON line per
bracketed compile step. This reader pairs control (archived directory) and
candidate (Actions backend) observations of the same family, joins them to
GitHub's jobs API for whole-job seconds, and evaluates the predeclared gate in
``docs/ci-cache-ownership.md``.

The reader never invents a number. A field it cannot supply is ``unknown``; a
counter an unavailable server did not report is ``null``. Records marked
``degraded`` or ``noncompliant`` are excluded from success evidence but kept in
the cost totals, because a fallback run still spends paid time.

The command line and Markdown view live in
``scripts.compiler_cache_report``, which reads the summary this module builds.

Examples
--------
>>> _worth_it(45.0, 12.0, 40.0)
True
>>> _worth_it(5.0, 5.0, 1.0)
True
>>> _worth_it(None, 5.0, 1.0) is None
True
"""

from __future__ import annotations

import typing as typ

from scripts import compiler_cache_cost as cost_reader
from scripts import compiler_cache_families as families_reader
from scripts import compiler_cache_gate as gate_reader
from scripts import compiler_cache_observations as observations_reader
from scripts import compiler_cache_pairs as pairs_reader
from scripts import compiler_cache_schema as schema
from scripts.compiler_cache_validation import InvalidEvidenceError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_SCOPE_MESSAGE = (
    "incremental_cost_seconds is family-scoped; a multi-family summary "
    "cannot attribute one value"
)


def _check_console_scope(
    families: cabc.Mapping[str, object],
    console: cabc.Mapping[str, object] | None,
) -> None:
    """Refuse a console cost that cannot be attributed to one family."""
    has_cost = (
        console is not None and console.get("incremental_cost_seconds") is not None
    )
    if len(families) > 1 and has_cost:
        raise InvalidEvidenceError(_SCOPE_MESSAGE)


def build_summary(
    records: cabc.Sequence[dict[str, object]],
    jobs: cabc.Sequence[cabc.Mapping[str, object]],
    names: cabc.Mapping[str, str],
    console: cabc.Mapping[str, object] | None,
) -> dict[str, object]:
    """Compute the experiment summary, leaving unsupported fields ``unknown``."""
    grouped = pairs_reader.pairs_for(records)
    every = observations_reader.records_by_family(records)
    _check_console_scope(every, console)
    context = pairs_reader.JoinContext(jobs, names)
    families = [
        families_reader.family_summary(
            family,
            grouped.get(family, {"control": [], "candidate": []}),
            context,
            every.get(family, []),
        )
        for family in sorted(set(grouped) | set(every))
    ]
    return {
        "schema_version": schema.SCHEMA_VERSION,
        "records": {
            "total": len(records),
            "by_state": {
                state: sum(1 for record in records if record["state"] == state)
                for state in sorted(schema.STATES)
            },
            "degraded_or_noncompliant": sum(
                1 for record in records if record["state"] != "ok"
            ),
        },
        "observations": observations_reader.classify_observations(records, jobs, names),
        "families": families,
        "cost": cost_reader.cost(records, jobs, names, console),
        "gate": gate_reader.evaluate(families, console),
    }
