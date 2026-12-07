# Audition validated integer crates at the BufferSize boundary (issue 777)

Status: COMPLETE — implementation and documentation are complete, and the pull
request is ready for the authorized merge.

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
  pass. Use typed parametrization and the repository's existing fixtures.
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
- [x] M2: Build the four trial checkouts (control, deranged, bounded-integer,
  nutype) with isolated Cargo targets and Python environments.
- [x] M3: Implement the four Rust adapters behind the unchanged
  `checked_buffer_size` and `BufferSize` API; run the existing Rust boundary
  tests and proptest for each.
- [x] M4: Build each trial's native extension and run the shared Python
  boundary matrix plus the existing boundary suites, verifying import origin in
  a fresh process.
- [x] M5: Compare const/default construction, error fidelity, generated API
  size, adapter complexity, and invariant preservation; record generated
  surface counts and adapter line counts.
- [x] M6: Compare the Wireframe frame-length clamping and checked-arithmetic
  workload; record why it does or does not change the Cuprum outcome.
- [x] M7: Write the decision note, update the documentation index and any
  affected design or developers' guide text, and commit.
- [x] M8: Run the repository gates, obtain CodeRabbit review, push the branch,
  and open a draft pull request that closes #777.
- [x] M9: Bring the pull request to equilibrium and hand it to the authorized
  merge. Equilibrium was reached on head `b08020c49`: hosted CI run
  `47928118357` and CodeScene passed, the ExecPlan and original-issue
  assessments cleared, and CodeRabbit approved the head.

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
- **The candidates do not own the production precedence.** All three adapters
  need the same 11-line `classify_rejection` helper, because every candidate
  collapses "above `usize`" and "above the cap" into one out-of-range outcome.
  The candidate therefore validates the range while the handwritten helper
  still decides which of the three stable messages a caller sees.
- **Measured generated surface (nightly-2026-12-03 `-Zunpretty=expanded`,
  stable 1.88.0 builds):** control 60 lines/4 impls/3 public items; deranged
  69/4/3; bounded-integer const-generic 69/4/3; nutype 206/16/7; the
  `bounded_integer!` macro form 2258/215/47 with 32 `unsafe` tokens.
- **The bounded-integer macro defeats the safe-crate boundary without a lint
  error.** `bounded_integer!` compiles in a crate with
  `#![forbid(unsafe_code)]`, because lints are suppressed for foreign macro
  expansions, yet the expansion contains 32 `unsafe` tokens (`new_unchecked`,
  `transmute`, and raw-pointer casts). A local `unsafe` block in the same crate
  is still rejected, which proves the probe environment. The const-generic
  `BoundedI64<1, 1 GiB>` form emits no vendor unsafe code in the using crate;
  its only unsafe token is the compiler-generated `TrivialClone` impl that the
  control also produces, so it is the only viable Bounded Integer adapter here.
- **Const construction works for all three candidates but not the current
  control.** `RangedI64::new`, `BoundedI64::new`, and nutype's
  `const_fn try_new` all compile in a `const` item on Rust 1.88.0; the control
  fails with E0015 because `usize::try_from` is not const. Const construction
  is not required by the stream boundary today, and no candidate supplies a
  valid `Default` for the `1..=1 GiB` range automatically.
- **The invariant survives in every adapter.** No adapter calls
  `new_unchecked`, derives a bypassing `From`, or exposes mutable access.
  `nutype` rejects `derive(From)` with validation, and `new_unchecked` is
  absent unless its feature is enabled. `deranged` and the const-generic
  Bounded Integer type keep their unchecked constructors `unsafe` and unused.
- **A pre-existing pump hang exists at `buffer_size = 1`.** The control hangs
  in a pipe-to-pipe pump on Linux at a one-byte buffer; sizes 2 and above
  complete. The behaviour is identical in every trial, so it is independent of
  the representation. The matrix drives one byte through consume and through
  the Rust constructor, and starts the pump integration at size 2.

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
- **2026-12-07:** Retain the handwritten `BufferSize` wrapper. The candidates
  add dependency surface, collapse error detail, and require the adapter to
  reconstruct the production precedence. Deranged and Bounded Integer add nine
  adapter lines and no vendor-generated code in the using crate; nutype adds
  146 expanded lines and 12 impls. None improves the boundary without changing
  behaviour.

## Outcomes & retrospective

**Outcome: retain the handwritten wrapper.** It has no dependencies, encodes
the exact three-message precedence, and expands to the smallest surface. Each
candidate adapter is nine lines of boundary code plus an eleven-line
classification helper that duplicates the production decision. Deranged and
Bounded Integer add one dependency and nine adapter lines, with no
vendor-generated code in the using crate; nutype adds seven dependency-tree
entries and 146 expanded lines with 12 extra impls. The Wireframe clamping
comparison shows that candidates can express clamping (`new_saturating`, or a
nutype sanitizer). Deranged and Bounded Integer change checked-arithmetic
overflow into rejection (`None`), while nutype saturates like the legacy clamp,
so no general numeric default follows from this audition.

Residual uncertainty: the Python matrix ran on 64-bit Linux CPython 3.12.13. A
32-bit cross-check ran the `cuprum-streams` library tests for every variant on
`i686-unknown-linux-musl`, so the conversion-overflow arm is executed through
the Rust constructor and the full-domain proptest; a 32-bit Python extension
was not built. Windows native pump handles were outside the matrix; consume and
the Rust constructor were exercised on this host. Vendor internals were not
proved; the evidence is the actual callable constructors plus the executable
boundary tests, not Kani, Verus, or Miri results for the candidate crates.

Delivery: hosted CI run `47928118357` passed every required check, CodeScene
passed, both assessment conversations cleared, and CodeRabbit approved the
accepted head. The squash merge is the remaining authorized lifecycle step.

## Conformance basis

- Issue #777 and tracker #757.
- `rust/cuprum-streams/src/lib.rs` at branch base `5c7c6f8b6`.
- `rust/cuprum-streams/src/buffer_size_tests.rs`, including the
  target-width exact-message tests added during the audition,
  `rust/cuprum-rust/src/stream_error_tests.rs`, and
  `cuprum/unittests/test_rust_streams_boundary_property.py`.
- [Audition evidence record](../buffer-size-representation-audition-evidence.md).
- Wireframe issue #992 and the
  [coordination comment](https://github.com/leynos/wireframe/issues/992#issuecomment-7486885168)
  for the separate clamping workload.

## Verification plan

For each of the four trials:

1. Confirm the checkout is clean and the candidate manifest uses a caret
   requirement. Record the resolved version from `Cargo.lock`.
2. Run `cargo test -p cuprum-streams` or the precise boundary test filter for
   `buffer_size`, `checked_buffer_size`, and the stream error classification.
3. Build the extension with `maturin develop` against the trial's Python
   environment and Cargo target.
4. In a fresh interpreter, print the extension file path and its SHA-256, and
   assert that path is inside the trial checkout. `maturin develop` installs
   the package as editable and writes the compiled
   `_rust_backend_native.abi3.so` into the checkout's `cuprum/` directory, so
   the checkout root, not `sys.prefix`, is the correct origin boundary.
5. Run the shared Python matrix and the existing boundary suites with
   `CUPRUM_REQUIRE_RUST_EXTENSION=1`.
6. Record the matrix result: input, expected class and message, observed class
   and message, and the trial that produced it.
7. Count the adapter lines, dependency tree entries, expanded generated API
   items, and any const/default construction that actually compiles.

### Observed results

All four trials used Rust 1.88.0 and CPython 3.12.13.
`cargo test -p cuprum-streams` passed 221 tests plus three doctests for the
control, deranged, and Bounded Integer adapters, and 222 tests plus three
doctests for nutype (the extra test is generated by nutype). The shared Python
matrix passed 13 tests per trial, and the five existing Python boundary suites
passed 209 tests per trial. The extension SHA-256 values were recorded per
trial by the origin test. The 32-bit cross-check on `i686-unknown-linux-musl`
passed 220 library tests for the control, deranged, and Bounded Integer, and
221 for nutype, including `buffer_size_tests::matches_bounds` over the full
`i64` domain. The maintained target-width test asserts the exact 32-bit
messages for `u32::MAX`, `u32::MAX + 1`, and `i64::MAX` on both targets. Each
adapter was also compiled into a standalone exact-message probe; all four
probes passed 3/3 on both targets.

| Measure                        | Control    | Deranged 0.5.9 | Bounded Integer 0.6.2 | Nutype 0.8.0 |
| ------------------------------ | ---------- | -------------- | --------------------- | ------------ |
| Normal dependency-tree entries | 19         | 20             | 20                    | 26           |
| Boundary block lines           | 34         | 43             | 43                    | 43           |
| Added `lib.rs` diff lines      | 0          | 20             | 20                    | 32           |
| Expanded adapter lines         | 60         | 69             | 69                    | 206          |
| Expanded impls                 | 4          | 4              | 4                     | 16           |
| Expanded public items          | 3          | 3              | 3                     | 7            |
| Const construction             | No (E0015) | Yes            | Yes                   | Yes          |
| Automatic `Default`            | No         | No             | No                    | No           |

The `bounded_integer!` macro form was measured separately at 2258 expanded
lines, 215 impls, 47 public items, and 32 `unsafe` tokens; it was not used in
the Cuprum trial because the const-generic form avoids injecting vendor unsafe
code into the safe crate. The Wireframe-style clamp probe produced identical
values for all four approaches at 0, 63, 64, 65, one below maximum, maximum,
one above maximum, and `usize::MAX`; checked addition of one at the maximum
returned the saturated maximum for the legacy clamp and nutype, but `None` for
deranged and Bounded Integer.

The final decision note records the versions, adapter code, counts, and results
that substantiate the outcome, and states the limits of the executable tests
and of any proof evidence retained from the existing suite.
