"""Read which pull-request legs a job runs a command on.

`ci.yml`'s `typecheck-test` is a matrix, and a step of it runs on a leg only
when the step's own guard admits that leg and the event. A reader of the step's
text alone cannot tell "the suite runs on a pull-request leg" from "the suite
runs on a leg a pull request never schedules", and those are different claims
about whether CI collects anything. :func:`pull_request_legs` composes the
matrix expansion with the guard so a contract can ask that question directly.

The guard is read through `ci_leg_matrix.admits_event` rather than
`ci_leg_matrix.admits`, because the question names an event and a guard may be
gated on one; see that function for why the permissive reading is unsafe in
this direction.
"""

from __future__ import annotations

import typing as typ

from tests.helpers.ci_leg_matrix import admits_event, matrix_legs
from tests.helpers.ci_workflows import steps
from tests.helpers.workflow_shell import script_runs_command

#: The event `pull_request_legs` resolves against. Named rather than spelled
#: inline at each use, so the lanes reported and the event they were resolved
#: against cannot drift apart.
_PULL_REQUEST: typ.Final = "pull_request"

#: One admitted leg, as its `key=value` fields. A leg is the identity of the
#: pull request lane, so a caller asking whether the suite runs on more than one
#: of them counts *these*, not the fields: reading the outer length would count
#: the matrix keys of a single leg and report any leg as several. The alias
#: exists to keep that distinction in the annotation rather than in a comment.
type Lane = tuple[str, ...]

#: One `(step name, lanes)` pair per step that admits at least one leg.
type StepLanes = tuple[str, tuple[Lane, ...]]


def normalized(condition: object) -> str:
    """Collapse the whitespace in a step guard so layout cannot decide a match.

    Guards are compared as text, and YAML folding or a reflow can change
    their spacing without changing what they mean.

    Parameters
    ----------
    condition : object
        A step's ``if:`` value as parsed, or ``None`` when the step has none.

    Returns
    -------
    str
        The guard with every run of whitespace collapsed to one space and the
        ends trimmed, or ``""`` for ``None``, so an unguarded step compares
        equal to an empty guard.

    Examples
    --------
    >>> normalized("always()  &&   steps.x.outputs.y ")
    'always() && steps.x.outputs.y'
    >>> normalized(None)
    ''
    """
    return " ".join(str(condition).split()) if condition is not None else ""


def pull_request_legs(
    workflow_name: str, job_name: str, target: str
) -> tuple[StepLanes, ...]:
    """Return the pull-request legs a workflow's job would run a target on.

    The suite selector is only evaluated if some job step runs the target on a
    lane a pull request actually schedules, and "runs" has two conditions that
    a reader of the step's text alone cannot separate: the step's own guard
    admits the leg, and the guard's event clauses hold for a pull request. A
    job whose suite step is gated on a matrix key no leg carries, or on another
    event, still contains the command text and would satisfy a text-only check
    while CI collected nothing on the branch that merges.

    The event half is why this reads the guard through
    `ci_leg_matrix.admits_event` rather than `ci_leg_matrix.admits`: the latter
    resolves a guard over the leg alone and treats an unmodellable clause as
    satisfied, which is the safe direction for the cache-ownership caller and
    the unsafe one here.

    Parameters
    ----------
    workflow_name : str
        The workflow file name, such as ``"ci.yml"``.
    job_name : str
        The job expected to run ``target``.
    target : str
        The command to look for, matched as a leading command rather than as a
        substring, so a mention inside another word or a comment does not
        count.

    Returns
    -------
    tuple of StepLanes
        One ``(step name, lanes)`` pair per step of that job that runs
        ``target`` and admits at least one leg, in declaration order.
        ``lanes`` holds one :data:`Lane` per admitted
        pull-request *leg* — a tuple of that leg's ``key=value`` fields — so
        its length is the number of lanes and not the number of matrix keys.
        Empty when no step does, which is the failure the caller reports.

    Raises
    ------
    AssertionError
        If the job or its steps are not the shape the readers narrow them to,
        or if a step running ``target`` carries a guard clause this reader
        cannot resolve for a pull request; see `ci_leg_matrix.admits_event`.
    """  # ruff: ignore[docstring-extraneous-exception] - raised by the readers this composes
    found: list[StepLanes] = []
    for step in steps(workflow_name, job_name):
        script = step.get("run")
        if not isinstance(script, str) or not script_runs_command(script, target):
            continue
        guard = normalized(step.get("if"))
        subject = (
            f"{workflow_name}:{job_name} step "
            f"{step.get('name', step.get('uses', '?'))!r}"
        )
        lanes = [
            tuple(f"{key}={leg[key]}" for key in sorted(leg))
            for leg in matrix_legs(workflow_name, job_name)
            if admits_event(guard, leg, _PULL_REQUEST, subject=subject)
        ]
        if lanes:
            found.append((str(step.get("name", step.get("uses", "?"))), tuple(lanes)))
    return tuple(found)
