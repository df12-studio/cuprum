"""Readers for the environment precedence GitHub applies to a workflow step.

GitHub evaluates a step's ``env`` expressions against the inherited workflow
and job environment (job over workflow), before merging the same step's own
entries. These readers let a contract test detect a job-level declaration that
changes the value a step's expressions see, and refuse a step-level declaration
of a variable the same step derives other values from.

See ``tests/test_ci_test_coverage_overlap.py`` for the coverage-lane contract.
"""

from __future__ import annotations

import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

#: The variable the coverage lanes derive their thread budgets from.
VCPU_VARIABLE: typ.Final[str] = "LINUX_RUNNER_VCPUS"


def inherited_vcpu_value(
    workflow: cabc.Mapping[str, object],
    job: cabc.Mapping[str, object],
) -> object:
    """Return the value a step's expressions see from the inherited scopes.

    Parameters
    ----------
    workflow : collections.abc.Mapping[str, object]
        The workflow-level ``env`` mapping.
    job : collections.abc.Mapping[str, object]
        The job-level ``env`` mapping.

    Returns
    -------
    object
        The job value when the job declares one, otherwise the workflow value,
        or ``None`` when neither declares one.
    """
    return job.get(VCPU_VARIABLE, workflow.get(VCPU_VARIABLE))


def vcpu_budget_defects(
    workflow: cabc.Mapping[str, object],
    job: cabc.Mapping[str, object],
    step: cabc.Mapping[str, object],
    expected: str,
) -> list[str]:
    """Return every reason the coverage thread budget is not the billed count.

    Parameters
    ----------
    workflow : collections.abc.Mapping[str, object]
        The workflow-level ``env`` mapping.
    job : collections.abc.Mapping[str, object]
        The job-level ``env`` mapping.
    step : collections.abc.Mapping[str, object]
        The step-level ``env`` mapping.
    expected : str
        The thread budget the billed runner shape justifies.

    Returns
    -------
    list[str]
        ``step-declaration`` when the step declares the constant, which its own
        expressions cannot see, and ``inherited-value`` when the inherited
        value is not ``expected``. Empty when the budget is the billed count.
    """
    defects: list[str] = []
    if VCPU_VARIABLE in step:
        defects.append("step-declaration")
    if inherited_vcpu_value(workflow, job) != expected:
        defects.append("inherited-value")
    return defects
