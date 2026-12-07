# Audition validated integer crates at the BufferSize boundary (issue 777)

Status: IN PROGRESS — planning and trial harness.

This ExecPlan is a living document. Keep Purpose, Constraints, Tolerances,
Risks, Progress, Surprises & discoveries, Decision log, Outcomes &
retrospective, Conformance basis, and Verification plan current at every
milestone.

## Purpose / big picture

Decide whether `deranged`, `bounded-integer`, or `nutype` improves Cuprum's
`BufferSize` validation boundary without changing its behaviour or weakening
its invariant. The existing boundary is a handwritten newtype in
`rust/cuprum-streams/src/lib.rs`: `BufferSize::new` accepts an `i64`, rejects
non-positive input, performs a checked conversion to `usize`, and rejects
values above the inclusive 1 GiB cap. Each failure carries a distinct stable
message that the Python boundary surfaces as `ValueError`.

The observable outcome is a short decision note that records the candidate
versions and features, the stable compiler, the adapter code, the comparison
results, and the decision. Retaining the handwritten wrapper is a valid
outcome. No candidate dependency enters the maintained Cargo manifest or
`Cargo.lock`; no public vendor type, unchecked construction, common macro
framework, or new factory is introduced.

The audition is an evidence exercise, not an adoption change. It also compares
the separate Wireframe frame-length clamping workload before any general
numeric default is proposed; Cuprum's result must not depend on Wireframe's
schedule, and Wireframe issue #992 may proceed independently.

## Constraints

- Use temporary isolated checkouts and a separate Cargo target directory and
  Python environment per trial. Keep the unmodified checkout as the handwritten
  control. Trial manifests use caret requirements and their own lockfiles.
- Keep candidate dependencies out of the maintained `rust/Cargo.toml`,
  `rust/cuprum-streams/Cargo.toml`, and `rust/Cargo.lock`. Do not expose a
  vendor type from `cuprum-streams`, add `unsafe` to `cuprum-streams`, or
  introduce unchecked construction in any adapter.
- Keep `newt-hype` and `the-newtype` outside this numeric audition. They remain
  candidates for nominal boilerplate and locally owned trait forwarding only;
  this audition does not require a shared macro framework or a new factory.
- Preserve the exact error precedence and messages: non-positive first, then
  target-dependent `usize` conversion overflow, then above-cap. Accepted values
  are `1..=1 GiB` inclusive.
- Drive the candidates and the control through the same Rust constructors and
  the real Python-to-stream integration boundary. Exercise negative, zero,
  minimum, maximum, maximum-plus-one, and large signed inputs, including
  target-dependent conversion overflow.
- Keep executable boundary tests alongside any proof, and state their limits.
  Existing Kani, Verus, or Miri results do not prove a vendor implementation or
  the Python and OS integration. Do not substitute a stub for a candidate's
  actual callable constructor.
- Compare const and default construction, error fidelity, generated API size,
  adapter complexity, and integration with the existing tests and proofs.
- Ensure each construction-validated candidate preserves the invariant: no
  unchecked mutation or derived construction may bypass validation.
- Keep the Python verification ownership-aware and context-managed. Verify the
  import origin in a fresh process for every variant so a stale wheel cannot
  pass. Use typed parametrisation and the repository's existing fixtures.
- Record the outcome in a short decision note using the repository's
  en-GB-oxendict spelling and documentation conventions.
- Do not block an independently useful Wireframe fix on this audition, and do
  not select a general numeric default from this single boundary.
- Build outside `/tmp`; use `/tmp` only for logs and scratch. Run gates
  sequentially and preserve compiler admission.

## Tolerances (exception triggers)

Stop and report if a trial cannot compile on the project's pinned stable
toolchain (`1.88.0`) without changing the maintained toolchain or a candidate's
documented feature set. Stop if a candidate requires a public vendor type at
the Cuprum boundary, an unchecked constructor, or an unsafe block in
`cuprum-streams` to preserve behaviour. Stop if the Python import origin cannot
be verified per variant, or if a trial's extension cannot be distinguished from
a stale build. Do not weaken an existing test or proof to make a candidate pass.

The audition may take as long as needed. Compiler admission queues are normal;
do not bypass them or start competing builds.

## Risks

- **Error precedence collapse.** A range-validating candidate often reports one
  "out of range" outcome for both conversion overflow and above-cap values, and
  a separate lower-bound outcome for non-positive values. An adapter that maps
  those outcomes back to the production messages may end up re-deriving the
  same target-dependent checks, so the candidate adds dependency surface
  without owning the boundary.
- **Generated-surface growth.** `nutype` and the `bounded_integer!` macro
  generate many trait implementations. The comparison must count generated API
  rather than only inspected source, or the adoption cost is understated.
- **Const/default mismatch.** A candidate may permit const construction that
  the production type does not need, or may require a feature that changes its
  generated surface. Record what is possible; do not change production
  behaviour merely because a candidate makes a const constructor available.
- **Stale-wheel false pass.** A compiled extension is keyed by module name, not
  by checkout. Each trial must prove in a fresh interpreter that the imported
  `cuprum._rust_backend_native` came from that trial's build.
- **Scope creep into a general numeric policy.** The Wireframe frame-length
  workload clamps rather than rejects, and its checked arithmetic has different
  semantics. Do not infer a general default from the BufferSize result.

## Progress

- [x] M0: Rename the branch, set the Lody session title, link the session on
  issue #777, and confirm SSH push and issue-comment access.
- [x] M1: Record this ExecPlan.
- [ ] M2: Build the four trial checkouts (control, deranged, bounded-integer,
  nutype) with isolated Cargo targets and Python environments.
- [ ] M3: Implement the four Rust adapters behind the unchanged
  `checked_buffer_size` and `BufferSize` API; run the existing Rust boundary
  tests and proptest for each.
- [ ] M4: Build each trial's native extension and run the shared Python
  boundary matrix plus the existing boundary suites, verifying import origin in
  a fresh process.
- [ ] M5: Compare const/default construction, error fidelity, generated API
  size, adapter complexity, and invariant preservation; record generated
  surface counts and adapter line counts.
- [ ] M6: Compare the Wireframe frame-length clamping and checked-arithmetic
  workload; record why it does or does not change the Cuprum outcome.
- [ ] M7: Write the decision note, update the documentation index and any
  affected design or developers' guide text, and commit.
- [ ] M8: Run the repository gates, obtain CodeRabbit review, push the branch,
  and open a draft pull request that closes #777.
- [ ] M9: Bring the pull request to equilibrium and merge once it is safe.

## Surprises & discoveries

Record each discovery with the evidence that produced it.

- The production validator distinguishes three failures in a fixed order, and
  the `i64::MAX` classification is target-dependent: on a 32-bit target the
  conversion fails first (`buffer_size is too large`), while on a 64-bit target
  the cap rejects it (`buffer_size exceeds the maximum permitted size`). The
  existing `stream_error_tests.rs` pins both arms with `cfg` tests.
- `deranged` 0.5.9's `RangedI64::new` is a `const fn` returning `Option<Self>`;
  its `TryFrom<i64>` error is a range error without separate lower/upper
  classification. `bounded-integer` 0.6.2 offers both a macro-generated type
  and const-generic `BoundedI64<MIN, MAX>`, also collapsing range failures.
  `nutype` 0.8.0 generates per-validator error variants and a `const_fn` flag,
  but has no target-dependent conversion step.
- Wireframe issue #992 already records that its frame-length consolidation
  must preserve legacy clamping semantics and does not need to wait for this
  audition.

## Decision log

- **2026-12-07:** Use temporary checkouts created from `git archive` under the
  ignored `.cache/audition-777/` tree, with one Cargo target and one Python
  virtual environment per trial. This keeps every trial isolated without
  expanding the maintained workspace or its lockfile.
- **2026-12-07:** Keep the public API exactly
  `BufferSize::new(i64) -> Result<Self, &'static str>` and the private
  `checked_buffer_size(i64) -> Result<usize, &'static str>` in every adapter,
  so the existing Rust tests and the compiled Python boundary run unchanged
  against each candidate.
- **2026-12-07:** Use `git archive` rather than Git worktrees for trials. A
  trial needs no Git metadata and must not create branches or refs that could
  be confused with the delivery branch.
- **2026-12-07:** Compare the Wireframe workload separately and do not use its
  clamping result to justify a Cuprum dependency or a general numeric default.

## Outcomes & retrospective

Pending. Record the final recommendation, the strongest evidence for and
against each candidate, and any residual uncertainty.

## Conformance basis

- Issue #777 and tracker #757.
- `rust/cuprum-streams/src/lib.rs` at branch base `5c7c6f8b6`.
- `rust/cuprum-streams/src/buffer_size_tests.rs`,
  `rust/cuprum-rust/src/stream_error_tests.rs`, and
  `cuprum/unittests/test_rust_streams_boundary_property.py`.
- Wireframe issue #992 for the separate clamping workload.

## Verification plan

For each of the four trials:

1. Confirm the checkout is clean and the candidate manifest uses a caret
   requirement. Record the resolved version from `Cargo.lock`.
2. Run `cargo test -p cuprum-streams` or the precise boundary test filter for
   `buffer_size`, `checked_buffer_size`, and the stream error classification.
3. Build the extension with `maturin develop` against the trial's Python
   environment and Cargo target.
4. In a fresh interpreter, print the extension file path and its SHA-256, and
   assert that path is inside the trial's virtual environment.
5. Run the shared Python matrix and the existing boundary suites with
   `CUPRUM_REQUIRE_RUST_EXTENSION=1`.
6. Record the matrix result: input, expected class and message, observed class
   and message, and the trial that produced it.
7. Count the adapter lines, dependency tree entries, expanded generated API
   items, and any const/default construction that actually compiles.

The final decision note records the commands, versions, counts, and results
that substantiate the outcome, and states the limits of the executable tests
and of any proof evidence retained from the existing suite.
