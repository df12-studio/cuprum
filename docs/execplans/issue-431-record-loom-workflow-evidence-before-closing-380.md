# Record Loom workflow evidence before closing #380 (#431)

This ExecPlan is a living document. The sections `Constraints`, `Tolerances`,
`Risks`, `Progress`, `Surprises & discoveries`, `Decision log`,
`Outcomes & retrospective`, `Conformance basis`, and `Verification plan` must
be kept up to date as work proceeds.

Status: COMPLETE — all required evidence is recorded on #431, #380 is
cross-linked, and this pull request delivers the execution record.

Branch: `issue-431-record-loom-workflow-evidence-before-closing-380`

Roadmap item: none.

Issue: [#431](https://github.com/leynos/cuprum/issues/431)

## Purpose / big picture

Issue [#380](https://github.com/leynos/cuprum/issues/380) added
production-linked Loom models and a daily scheduled workflow. Pull request
[#405](https://github.com/leynos/cuprum/pull/405) merged that work at
2026-09-21T00:33:25Z, closing #380. The merged workflow did not have its
first-run operational evidence recorded, which follow-up issue #431 requires
before the #380 closure can be considered complete.

This plan records that evidence from the actual GitHub Actions runs:

- a manual `workflow_dispatch` full run on `main`, with its verbatim summary;
- the first scheduled run on `main` after the merge; and
- a later scheduled run, as supporting evidence that the schedule continues to
  succeed.

The deliverable is an auditable execution record plus the GitHub issue comments
that close #431. It changes no production source, test, workflow configuration,
or dependency manifest. A pull request is required by the delivery
instructions, so this ExecPlan is the one committed artefact; transient run
evidence stays in this record and the issue comments as `AGENTS.md` directs.

## Constraints

- Do not modify production source, tests, `.github/workflows/loom.yml`, the
  Loom driver, or any dependency manifest. The only repository change is this
  execution record.
- Evidence must be read from the actual runs. Configuration or source code is
  not evidence of what a run reported.
- The manual-run summary must report all of the following:
  - a commit equal to the run's reported head SHA;
  - mode `full`;
  - equal, non-zero discovered and executed model counts;
  - bounds of 3 preemptions, 2,000 branches, and 4 threads;
  - Cargo and rustc versions of `1.87.0`; and
  - elapsed time in seconds.
- The model counts are Rust test counts, not model invocations or explored
  interleavings. The record must say so.
- Record the first scheduled run after the merge whether or not its logs are
  still retained. If the logs have expired, record its metadata and outcome
  only, and say that the logs were unavailable.
- Do not reopen #380. Cross-link the evidence from a comment on it.
- Close #431 only after the manual run succeeds and both scheduled-run records
  are posted.
- Use en-GB-oxendict spelling. Wrap prose at 80 columns and fenced code at
  120 columns.

## Tolerances (exception triggers)

- Code, configuration, and non-ExecPlan documentation budgets are zero net
  lines. This ExecPlan is excluded from every size count. Stop and escalate if
  the evidence requires any other repository change.
- Stop and escalate if the manual run fails, or a required summary field is
  missing or wrong. Keep the failure summary and logs, open a separate defect
  issue, link it from #431, and leave #431 open.
- Stop and escalate if #431 is already closed or its required evidence differs
  from the list in `Constraints`.
- Waiting budget: the workflow job has a 30-minute timeout. Queue time before
  the job starts is controlled by GitHub and is not bounded by the repository.
  Do not cancel and restart a queued run merely because it is waiting.
- Stop and escalate if a scheduled run's event is not `schedule`, its branch is
  not `main`, or its conclusion is not `success` when the issue requires it.

## Risks

- **Delayed starts.** GitHub can delay scheduled and manual starts. The first
  scheduled run was created at 21:05:51 UTC, four hours after the nominal 17:15
  UTC cron. Its `schedule` event and the single cron in the workflow identify
  it as the configured schedule; the delay is not a cron defect.
- **Log retention.** Workflow logs expire after a retention period. The first
  scheduled run's log was retrieved on 2026-12-02. If it later expires, the
  summary quoted here remains the durable evidence.
- **Toolchain drift.** The first scheduled run reports Cargo and rustc
  `1.85.0`. Commit `4f5bb913` pinned `1.85.0`, so those values are correct for
  that commit. The current workflow pins `1.87.0`. Do not present the older
  version as a failure of the current manual run.
- **Different commits.** The latest scheduled run at the time of writing is on
  `43a1c47c`, while `main` is `ae3530b34`. Record the difference rather than
  implying that the scheduled lane has run on the manual-run commit.
- **Run identification.** `workflow_dispatch` creates one run. Identify it by
  its run ID, not by "the latest run", so a concurrent scheduled run cannot be
  mistaken for it.

## Progress

- [x] 2026-12-02 00:56Z: confirmed #431 is open, no manual Loom run exists, and
      the remote task branch was absent.
- [x] 2026-12-02 00:57Z: renamed the worktree branch to
      `issue-431-record-loom-workflow-evidence-before-closing-380`, pushed it,
      and set its upstream to
      `origin/issue-431-record-loom-workflow-evidence-before-closing-380`.
- [x] 2026-12-02 00:58Z: dispatched run
      [46783339860](https://github.com/leynos/cuprum/actions/runs/46783339860)
      on `main` at `ae3530b346fa45bfb3202d8322729754b44963b1`.
- [x] 2026-12-02 00:59Z: posted the Lody session link comment at
      [#issuecomment-7331173153](https://github.com/leynos/cuprum/issues/431#issuecomment-7331173153).
- [x] 2026-12-02 01:00Z: verified the first scheduled run
      [35655135345](https://github.com/leynos/cuprum/actions/runs/35655135345)
      and retrieved its summary.
- [x] 2026-12-02 01:00Z: verified the latest scheduled run
      [46600902065](https://github.com/leynos/cuprum/actions/runs/46600902065)
      and retrieved its summary.
- [x] 2026-12-02 01:03Z: manual run `46783339860` completed with conclusion
      `success`; every required summary field was verified against the run.
- [x] 2026-12-02 01:04Z: manual-run evidence comment posted at
      [#issuecomment-7331276864](https://github.com/leynos/cuprum/issues/431#issuecomment-7331276864).
- [x] 2026-12-02 01:04Z: scheduled-run evidence comment posted at
      [#issuecomment-7331279628](https://github.com/leynos/cuprum/issues/431#issuecomment-7331279628),
      and the cross-link posted at
      [#issuecomment-7331284851](https://github.com/leynos/cuprum/issues/380#issuecomment-7331284851).
- [x] 2026-12-02 01:04Z: #431 closed as completed; #380 remains closed.
- [ ] Pull request merged.

## Surprises & discoveries

- The first scheduled run's summary reports Cargo and rustc `1.85.0`. At commit
  `4f5bb913`, `.github/workflows/loom.yml` pinned toolchain `1.85.0`, so the
  summary is correct for that run. The current workflow pins `1.87.0`; the
  current version requirement applies to the manual run.
- The first scheduled run started at 21:05:51 UTC rather than 17:15 UTC. The
  run's event is `schedule` and the workflow contains exactly one cron,
  `15 17 * * *`, so this is a delayed start rather than a different trigger.
- The latest scheduled run succeeded on `43a1c47c`, one commit before the
  current `main` head `ae3530b34`.

## Decision log

- D1. Record the evidence in this ExecPlan.
  Rationale: the issue's coding plan says to make no repository changes, but
  the delivery instruction requires a pull request, which requires at least one
  commit. `AGENTS.md` keeps transient validation results in the pull request or
  execution record. This file is that record; no durable design document,
  developer guide, or user guide is changed. Date/Author: 2026-12-02, leynos.
- D2. Treat run `35655135345` as the first scheduled run.
  Rationale: an authenticated query returns it as the earliest `schedule` run on
  `main` after PR #405 merged at 2026-09-21T00:33:25Z. Its creation time is
  21:05:51 UTC. Date/Author: 2026-12-02, leynos.
- D3. Record the latest scheduled run even when its head SHA differs from the
  manual run's head SHA. Rationale: it shows that the scheduled lane continues
  to succeed, and the record states the SHA difference so it does not imply
  same-commit coverage. Date/Author: 2026-12-02, leynos.
- D4. Use an authenticated `gh` client with a clean environment.
  Rationale: the issue's plan records that anonymous access returns HTTP 403
  for logs. The clean environment removes the Lody Git credential routing and
  keeps the identity check pinned to `/usr/bin/gh` authenticated as `leynos`.
  Date/Author: 2026-12-02, leynos.

## Context and orientation

The relevant repository surfaces are:

- `.github/workflows/loom.yml` — the scheduled and manual `Loom` workflow. It
  has one job, `Full bounded Loom models`, a 30-minute timeout, the cron
  `15 17 * * *`, and a `workflow_dispatch` trigger with no inputs. The summary
  step runs with `always()` and appends `loom-summary.md` to
  `GITHUB_STEP_SUMMARY`.
- `scripts/run_loom.py` — the driver. It discovers the Loom target, executes
  it with `RUSTFLAGS="--cfg loom -D warnings"`, rejects zero or mismatched
  counts, and prints the Markdown summary that becomes the job summary. The
  full bounds are 3 preemptions, 2,000 branches, and 4 threads.
- `rust/cuprum-rust/tests/loom.rs` — the Loom target. The source declares six
  tests; the observed count is what the record reports.
- `docs/design-loom-native-pump-model.md` — the model actors, resources, and
  claim limits.
- `docs/developers-guide.md`, section “Loom native-pump lifecycle models” —
  local commands, cache behaviour, triage, and reproduction.

The inspected base revision is `ae3530b346fa45bfb3202d8322729754b44963b1` on
`main`. Issue #431 was created at 2026-09-19T17:37:03Z and was open at the
start of this work. PR #405 merged at 2026-09-21T00:33:25Z with merge commit
`13dc6399c78693a102b2ee0632d5222de624e776`.

## Conformance basis

Upstream artefacts inspected on 2026-12-02:

- Issue #431, “Record Loom workflow evidence before closing #380”.
- Issue #380, “Add production-linked Loom harnesses and daily scheduled
  concurrency testing”, closed at 2026-09-21T00:33:27Z.
- Pull request #405, “Add Loom native-pump lifecycle models (#380)”.
- `AGENTS.md`, especially the documentation-maintenance, change-quality, and
  Markdown rules.
- `.github/workflows/loom.yml` at `main` and at `4f5bb913`.

Named requirements and gaps:

- `REQ-manual-dispatch` — dispatch the registered `Loom` workflow on `main`.
- `REQ-manual-summary` — verify that the full job succeeds and that its summary
  reports commit, tool versions, model count, bounds, and elapsed time.
- `REQ-scheduled-first` — record the first scheduled 17:15 UTC run on `main`
  and its outcome.
- `REQ-issue-record` — add the run URLs and summaries to #431 before closing
  it.
- `GAP-first-run-evidence` — no manual run or recorded first scheduled run
  existed before this work.

Trace links:

```plaintext
REQ-manual-dispatch -> EP-M1 -> run 46783339860
REQ-manual-summary  -> EP-M1 -> verified job summary
REQ-scheduled-first -> EP-M2 -> run 35655135345
REQ-issue-record    -> EP-M3 -> #431 comments and #380 cross-link
GAP-first-run-evidence -> EP-M1, EP-M2, EP-M3
```

## Verification plan

### Abstract model

The evidence model has one record per GitHub Actions run:

- run identity: run ID, URL, event, branch, head SHA, creation time;
- job identity: job ID, name, conclusion;
- summary fields: commit, mode, discovered count, executed count, bounds,
  Cargo version, rustc version, elapsed seconds.

The expected result for the manual run is a successful job whose summary commit
equals the run head SHA, whose mode is `full`, whose counts are equal and
non-zero, whose bounds are `3/2000/4`, whose tool versions are `1.87.0`, and
whose elapsed value is a positive number of seconds. Malformed or missing
fields reject the evidence; they are not inferred.

### Invariants and lemmas

- `INV-manual-commit` — the summary commit equals the manual run's head SHA.
- `INV-manual-mode` — the manual summary mode is `full`.
- `INV-counts` — discovered equals executed, and both are greater than zero.
- `INV-bounds` — preemptions, branches, and threads are 3, 2,000, and 4.
- `INV-toolchain` — the manual summary reports Cargo and rustc `1.87.0`.
- `INV-elapsed` — the manual summary reports a positive elapsed time with a
  seconds unit.
- `INV-scheduled-event` — the first scheduled run has event `schedule`, branch
  `main`, and a creation time after the PR #405 merge.
- `INV-scheduled-outcome` — the first scheduled run's conclusion is `success`.
- `L-summary-source` — the log line that prints the summary is produced by the
  same driver invocation that the workflow appends to the job summary.

### Axioms (trusted, not verified here)

- `AXIOM-github-metadata` — the GitHub Actions API faithfully reports run
  event, branch, head SHA, creation time, and conclusion.
- `AXIOM-github-logs` — the downloaded job log faithfully contains the process
  output from the job.
- `AXIOM-summary-append` — the workflow's summary step appends the driver's
  `loom-summary.md` to the job summary without altering its values.

No claim is made here about the internal correctness of GitHub Actions, Cargo,
rustc, or Loom.

### Methods per obligation

- `INV-manual-commit`, `INV-manual-mode`, `INV-counts`, `INV-bounds`,
  `INV-toolchain`, `INV-elapsed`. Method: authenticated run metadata query plus
  verbatim extraction of the summary from the job log. Evidence:
  `gh run view 46783339860` and
  `gh run view 46783339860 --log --job 143126904874`. Discharge: every field is
  present and matches the stated value. Non-vacuity: the scheduled runs report
  different commits, elapsed times, and (for the first scheduled run) a
  different toolchain, so the fields are read per run rather than copied from a
  template. A mismatched commit or a missing field fails acceptance.
- `INV-scheduled-event`, `INV-scheduled-outcome`.
  Method: authenticated run metadata query for run `35655135345`, plus an
  earliest-run query after the merge time. Evidence: `gh run view 35655135345`
  and the workflow-runs API filtered by `event=schedule` and `branch=main`.
  Discharge: the earliest run after the merge is `35655135345`, its event is
  `schedule`, its branch is `main`, and its conclusion is `success`.
  Non-vacuity: a later run with the same event and branch is also returned, so
  the ordering assertion is discriminating.
- `L-summary-source`.
  Method: inspect the workflow's summary step and the driver's `markdown()`
  method, then compare the log text with the documented fields. Evidence:
  `scripts/run_loom.py` and `.github/workflows/loom.yml`. Discharge: the log
  contains the driver's heading and field labels.

### Formal verification decision

The obligations are metadata equality and presence checks over a single
observed run. Bounded model checking, property testing, and formal proof would
add no useful rigour to an operational record. The selected methods are
proportionate, and the residual gap is that GitHub's own reporting is trusted.

### Suggested BDD features

Not applicable. There is no application behaviour under test; the acceptance
artefact is a verified operational record.

## Plan of work

### `EP-M1` Dispatch and verify the manual run

Dispatch `loom.yml` on `main`, identify the resulting `workflow_dispatch` run
by ID, wait for completion, and extract the summary from the job log. Verify
every field against `INV-manual-commit` through `INV-elapsed`. Post one
structured comment on #431 with the run URL, job URL, event, branch, head SHA,
conclusion, and the verbatim summary in a fenced code block.

### `EP-M2` Verify the scheduled runs

Query the workflow's `schedule` runs on `main` after the PR #405 merge and
confirm that `35655135345` is the earliest. Record its URL, event, branch, head
SHA, creation time, conclusion, job URL, and summary. Record the latest
scheduled run's URL, head SHA, conclusion, and summary as supporting evidence,
stating any SHA difference from the manual run.

### `EP-M3` Record, close, and deliver

Post the scheduled-run evidence on #431. Post a short cross-reference comment
on #380 linking both #431 evidence comments and stating that the post-merge
acceptance evidence is recorded. Close #431. Commit this ExecPlan, push the
branch, and open a draft pull request with `Closes #431`, the session
reference, and the evidence links.

## Milestones and plateaus

- `EP-M1` outcome: a successful manual full run with a verified summary.
  Requirements: `REQ-manual-dispatch`, `REQ-manual-summary`. Acceptance
  evidence: run `46783339860` and its job log. Conformance check:
  - requirements satisfied: dispatch and summary verification;
  - design still followed: no repository code or configuration changed;
  - upstream assumptions still valid: the workflow accepts `workflow_dispatch`;
  - no unapproved public interface or dependency change;
  - no unapproved trust boundary or persisted-format change;
  - trace links current.
  Recovery: rerun only after a confirmed workflow defect; a queued run is not a
  defect. Remaining gaps: scheduled evidence. Compatibility decision: none.
- `EP-M2` outcome: verified scheduled evidence.
  Requirements: `REQ-scheduled-first`. Acceptance evidence: runs `35655135345`
  and `46600902065`. Conformance check:
  - requirements satisfied: earliest-run query and both summaries;
  - design still followed: no repository change;
  - upstream assumptions still valid: the cron and dispatch triggers are
    unchanged;
  - no unapproved public interface or dependency change;
  - no unapproved trust boundary or persisted-format change;
  - trace links current.
  Recovery: if logs have expired, record metadata and outcome and state the
  expiry. Remaining gaps: issue comments and closure. Compatibility decision:
  none.
- `EP-M3` outcome: #431 closed with all evidence, #380 cross-linked, and a
  draft pull request open. Requirements: `REQ-issue-record`,
  `GAP-first-run-evidence`. Acceptance evidence: the issue comment URLs and the
  pull request. Conformance check:
  - requirements satisfied: all four requirements;
  - design still followed: only this ExecPlan is committed;
  - upstream assumptions still valid: #380 remains closed;
  - no unapproved public interface or dependency change;
  - no unapproved trust boundary or persisted-format change;
  - trace links current.
  Recovery: if a comment fails to post, retry from the saved body file; no run
  needs repeating. Remaining gaps: none after the pull request merges.
  Compatibility decision: none.

## Concrete steps

Working directory: the repository worktree root.

```plaintext
gh workflow run loom.yml --ref main
-> https://github.com/leynos/cuprum/actions/runs/46783339860

gh run view 46783339860 --json status,conclusion,headSha,jobs
-> status completed, conclusion success, headSha ae3530b34...

gh run view 46783339860 --log --job 143126904874
-> ### Loom model summary ... (fields as recorded below)

gh run view 35655135345 --json event,headBranch,headSha,conclusion,createdAt
-> schedule, main, 4f5bb913..., success, 2026-09-21T21:05:51Z

gh run view 46600902065 --json event,headBranch,headSha,conclusion,createdAt
-> schedule, main, 43a1c47c..., success, 2026-12-01T07:44:53Z
```

## Artefacts and notes

Run metadata:

| Run                                                                      | Event               | Branch | Head SHA                                   | Created (UTC)        | Conclusion |
| ------------------------------------------------------------------------ | ------------------- | ------ | ------------------------------------------ | -------------------- | ---------- |
| [46783339860](https://github.com/leynos/cuprum/actions/runs/46783339860) | `workflow_dispatch` | `main` | `ae3530b346fa45bfb3202d8322729754b44963b1` | 2026-12-02T00:58:06Z | success    |
| [35655135345](https://github.com/leynos/cuprum/actions/runs/35655135345) | `schedule`          | `main` | `4f5bb9136f83f962ef14a47e08de3e9adcf211ac` | 2026-09-21T21:05:51Z | success    |
| [46600902065](https://github.com/leynos/cuprum/actions/runs/46600902065) | `schedule`          | `main` | `43a1c47cbbe66e40f6448f1679c6138353f18a64` | 2026-12-01T07:44:53Z | success    |

First scheduled run summary (`35655135345`, job `106516695261`):

```text
### Loom model summary

- commit: `4f5bb9136f83f962ef14a47e08de3e9adcf211ac`
- mode: `full`
- models discovered: 6
- models executed: 6
- bounds: preemptions=3, branches=2000, threads=4
- cargo: `cargo 1.85.0 (d73d2caf9 2024-12-31)`
- rustc: `rustc 1.85.0 (4d91de4e4 2025-02-17)`
- elapsed: 34.460s
```

Latest scheduled run summary (`46600902065`, job `142481571297`):

```text
### Loom model summary

- commit: `43a1c47cbbe66e40f6448f1679c6138353f18a64`
- mode: `full`
- models discovered: 6
- models executed: 6
- bounds: preemptions=3, branches=2000, threads=4
- cargo: `cargo 1.87.0 (99624be96 2025-05-06)`
- rustc: `rustc 1.87.0 (17067e9ac 2025-05-09)`
- elapsed: 12.721s
```

Manual run summary (`46783339860`, job `143126904874`):

```text
### Loom model summary

- commit: `ae3530b346fa45bfb3202d8322729754b44963b1`
- mode: `full`
- models discovered: 6
- models executed: 6
- bounds: preemptions=3, branches=2000, threads=4
- cargo: `cargo 1.87.0 (99624be96 2025-05-06)`
- rustc: `rustc 1.87.0 (17067e9ac 2025-05-09)`
- elapsed: 15.662s
```

## Outcomes & retrospective

The follow-up acceptance evidence is complete. The manual full run succeeded on
the current `main` head `ae3530b34` with the required `1.87.0` toolchain, six
discovered and six executed Rust tests (not model invocations or explored
interleavings), the 3/2,000/4 bounds, and 15.662 seconds elapsed. The first
scheduled run after the PR #405 merge, `35655135345`, succeeded on `4f5bb913`;
it is the earliest of 71 retained scheduled runs. The supporting scheduled run
`46600902065` succeeded on `43a1c47c` with the current toolchain.

The recorded evidence is on #431, and #380 carries a cross-link. No defect was
found, so no repair or separate defect issue was needed. The lesson is that the
first retained scheduled run can be delayed by hours and can predate the
current toolchain; the record must state the run's own commit and versions
rather than the current workflow's expectations.

## Revision notes

- Initial draft: records the dispatched manual run, the verified scheduled
  runs, the evidence model, and the delivery steps. The manual summary is
  pending.
- Completion: records the successful manual run `46783339860` and its
  verbatim summary, marks the evidence comments and issue closure complete, and
  updates the status to `COMPLETE` for delivery through the pull request.
