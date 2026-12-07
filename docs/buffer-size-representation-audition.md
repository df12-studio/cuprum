# BufferSize representation audition (issue 777)

Status: complete, 7 December 2026. Decision: retain the handwritten
`BufferSize` wrapper.

## Question

Does `deranged`, `bounded-integer`, or `nutype` improve the validation boundary
around `BufferSize` without changing its behaviour or weakening its invariant?
The boundary is defined in `rust/cuprum-streams/src/lib.rs`: `BufferSize::new`
accepts an `i64`, rejects non-positive input, performs a checked conversion to
`usize`, and accepts the inclusive range `1..=1 GiB`. Each failure carries a
distinct stable message that reaches Python as `ValueError`.

Retaining the handwritten wrapper was an explicitly valid outcome. `newt-hype`
and `the-newtype` were out of scope: this audition did not need a shared macro
framework or a new factory, and no trait-forwarding adoption was proposed.

## Method

Four isolated checkouts were created from the delivery branch with
`git archive`. Each had its own Cargo target directory, Python virtual
environment, and `maturin develop` extension build. The control's production
code was unmodified; every trial received the same temporary Python matrix
module. The candidate trials changed only the validation implementation and the
dependency stanza: each validated the input with its candidate type, converted
the validated value, and stored it in the unchanged `BufferSize(usize)`.

| Trial           | Dependency                  | Features                               | Resolved |
| --------------- | --------------------------- | -------------------------------------- | -------- |
| Control         | none                        | none                                   | none     |
| Deranged        | `deranged = "0.5.9"`        | defaults                               | 0.5.9    |
| Bounded Integer | `bounded-integer = "0.6.2"` | defaults (const-generic form)          | 0.6.2    |
| Nutype          | `nutype = "0.8.0"`          | defaults plus the `const_fn` attribute | 0.8.0    |

The builds and tests used the project's pinned stable compiler, Rust 1.88.0,
and CPython 3.12.13. Candidate dependencies never entered the maintained
`rust/Cargo.toml`, `rust/cuprum-streams/Cargo.toml`, or `rust/Cargo.lock`.

Every adapter kept the production API exactly:

```rust
fn checked_buffer_size(buffer_size: i64) -> Result<usize, &'static str>;
pub struct BufferSize(usize);
impl BufferSize {
    pub fn new(size: i64) -> Result<Self, &'static str>;
}
```

The audition compared validator adapters: each candidate validates the input,
converts the validated value, and stores it in the unchanged
`BufferSize(usize)`. A design that stores a vendor type inside `BufferSize` was
not auditioned, because the production type exposes only the `usize` value and
such a field would add no behaviour.

The shared Python matrix called `cuprum._rust_backend_native` directly, because
the Python shim validates `buffer_size` itself and would otherwise hide the
compiled boundary. Rejections covered negative, zero, maximum-plus-one, 4 GiB,
`i64::MIN`, and `i64::MAX` through both entry points. Accepted transfers
covered size 1, the default, and the maximum through consume, and size 2 and
the default through the pump; the one-byte pump case is excluded because the
control hangs there (see the limits below). The matrix also proved each
extension's origin and SHA-256 in a fresh process. A separate 32-bit
cross-check ran the `cuprum-streams` library tests for every variant on
`i686-unknown-linux-musl` with Rust 1.88.0, exercising the full-domain boundary
proptest against a 32-bit `usize`.

## Adapter code

All three candidates collapse "above `usize`" and "above the cap" into one
out-of-range result. Each adapter therefore needs the same classification
helper, which restates the production precedence:

```rust
fn classify_rejection(buffer_size: i64) -> &'static str {
    if buffer_size <= 0 {
        "buffer_size must be greater than zero"
    } else if usize::try_from(buffer_size).is_err() {
        "buffer_size is too large"
    } else {
        "buffer_size exceeds the maximum permitted size"
    }
}
```

Deranged:

```rust
use deranged::RangedI64;
const MAX_BUFFER_SIZE_I64: i64 = MAX_BUFFER_SIZE as i64;

fn checked_buffer_size(buffer_size: i64) -> Result<usize, &'static str> {
    match RangedI64::<1, MAX_BUFFER_SIZE_I64>::new(buffer_size) {
        Some(size) => usize::try_from(size.get()).map_err(|_| "buffer_size is too large"),
        None => Err(classify_rejection(buffer_size)),
    }
}
```

Bounded Integer, const-generic form:

```rust
use bounded_integer::BoundedI64;
const MAX_BUFFER_SIZE_I64: i64 = MAX_BUFFER_SIZE as i64;

fn checked_buffer_size(buffer_size: i64) -> Result<usize, &'static str> {
    match BoundedI64::<1, MAX_BUFFER_SIZE_I64>::new(buffer_size) {
        Some(size) => usize::try_from(size.get()).map_err(|_| "buffer_size is too large"),
        None => Err(classify_rejection(buffer_size)),
    }
}
```

Nutype:

```rust
const MAX_BUFFER_SIZE_I64: i64 = MAX_BUFFER_SIZE as i64;

mod validated {
    use nutype::nutype;

    #[nutype(
        const_fn,
        validate(greater_or_equal = 1, less_or_equal = crate::MAX_BUFFER_SIZE_I64),
        derive(Debug, Clone, Copy),
    )]
    pub(crate) struct BufferSizeRange(i64);
}

use validated::BufferSizeRange;

fn checked_buffer_size(buffer_size: i64) -> Result<usize, &'static str> {
    match BufferSizeRange::try_new(buffer_size) {
        Ok(size) => usize::try_from(size.into_inner()).map_err(|_| "buffer_size is too large"),
        Err(_) => Err(classify_rejection(buffer_size)),
    }
}
```

## Comparison

| Criterion                     | Handwritten          | Deranged       | Bounded Integer | Nutype             |
| ----------------------------- | -------------------- | -------------- | --------------- | ------------------ |
| Normal dependency entries     | 19                   | 20             | 20              | 26                 |
| Boundary block                | 34 lines             | 43 lines       | 43 lines        | 43 lines           |
| Expanded adapter lines        | 60                   | 69             | 69              | 206                |
| Expanded impls                | 4                    | 4              | 4               | 16                 |
| Expanded public items         | 3                    | 3              | 3               | 7                  |
| Const construction            | No                   | Yes            | Yes             | Yes                |
| Automatic `Default`           | No                   | No             | No              | No                 |
| Error detail for rejection    | Three exact messages | One unit error | One unit error  | Two bound variants |
| Adapter re-derives precedence | No                   | Yes            | Yes             | Yes                |
| Vendor `unsafe` emitted       | No                   | No             | No              | No                 |

### Error fidelity

The production boundary distinguishes three failures, and the `i64::MAX`
message is target-dependent:

- `buffer_size must be greater than zero` for any non-positive value;
- `buffer_size is too large` when the value does not fit the target `usize`;
- `buffer_size exceeds the maximum permitted size` when it fits `usize` but is
  above 1 GiB.

Deranged's `TryFromIntError` and Bounded Integer's `TryFromError` are unit
structs with one general display string
(`out of range integral type conversion attempted` and
`out of range conversion to bounded integer attempted` respectively), so they
carry strictly less information than the typed messages. Nutype's generated
error enum separates `GreaterOrEqualViolated` from `LessOrEqualViolated` with
bound-specific "too small" and "too big" messages, but it has no notion of the
target-dependent `usize` conversion. In every case the adapter reconstructs the
production decision from the original `i64`, and the vendor message never
reaches Python, which is the same logic the handwritten helper already states
once.

### Generated API size

Expansion used `-Zunpretty=expanded` on `nightly-2026-12-03`; the builds under
test remained on stable 1.88.0. Deranged and the const-generic Bounded Integer
type generate no code in the using crate beyond the adapter, so their expanded
size matches the control plus nine lines. Nutype expands to 206 lines, 16
impls, and seven public items for the same nine-line validation decision.

The `bounded_integer!` macro form is a separate case: it expanded to 2258
lines, 215 impls, 47 public items, and 32 `unsafe` tokens. It compiles in a
crate with `#![forbid(unsafe_code)]` only because lints are suppressed for
foreign macro expansions; a local `unsafe` block in the same probe crate was
still rejected. For an audited safe crate that treats `forbid(unsafe_code)` as
a real boundary, the macro form is not acceptable. The const-generic form emits
no vendor `unsafe` code in the using crate; its only `unsafe` token is the
compiler-generated `TrivialClone` impl that the control also produces, and
nutype has a second such impl from its generated error enum. The const-generic
form was the form auditioned.

### Const and default construction

`RangedI64::new`, `BoundedI64::new`, and nutype's `const_fn try_new` all
compile in a `const` item. The handwritten implementation does not, because
`usize::try_from` is not a `const fn`; a const handwritten constructor would
have to compare in a wider type. Const construction is not required by the
stream boundary today, so this is not a reason to adopt a dependency. No
candidate supplies a valid `Default` for the `1..=1 GiB` range automatically,
and adding one would change the production API.

### Invariant preservation

No adapter calls an unchecked constructor, exposes a vendor type publicly, or
adds mutable access:

- Deranged keeps its value private and offers `new`, `get`, and read-only
  access; `new_unchecked` remains `unsafe` and unused.
- The const-generic Bounded Integer type offers checked `new` and checked
  `new_mut`; its `new_unchecked`, `new_mut_unchecked`, and `get_mut` remain
  `unsafe` and unused.
- Nutype generates `try_new` only for a validated type; `new_unchecked` is
  absent unless its feature is enabled, and `derive(From)` is rejected when
  validation is present.

## Executable evidence

- `cargo test -p cuprum-streams --all-features` with
  `RUSTFLAGS="-D warnings -C codegen-units=1"`: 221 tests and three doctests
  passed for the control, deranged, and Bounded Integer adapters; 222 tests and
  three doctests passed for nutype, whose macro generates one additional test.
- The shared Python matrix: 13 tests passed per trial, covering both entry
  points' exact rejection messages, accepted size 1/default/maximum through
  consume, accepted size 2/default through pump, and extension origin.
- The existing Python boundary suites: 209 tests passed per trial.
- The 32-bit cross-check on `i686-unknown-linux-musl`: 220 library tests passed
  for the control, deranged, and Bounded Integer, and 221 for nutype, including
  `buffer_size_tests::matches_bounds` over the full `i64` domain.
- The deterministic target-width test in `buffer_size_tests.rs` passed on
  both targets, and standalone exact-message probes for all four adapters
  passed on both targets. On 64-bit, `u32::MAX`, `u32::MAX + 1`, and `i64::MAX`
  all report `buffer_size exceeds the maximum permitted size`. On 32-bit,
  `u32::MAX` reports the cap message, while `u32::MAX + 1` and `i64::MAX` report
  `buffer_size is too large`.
- The Wireframe-style clamp probe: clamping produced identical values for
  0, 63, 64, 65, maximum − 1, maximum, maximum + 1, and `usize::MAX` across the
  handwritten clamp, deranged, Bounded Integer, and nutype sanitizer. Checked
  addition of one at the maximum saturated to the maximum for the legacy clamp
  and nutype, but returned `None` for deranged and Bounded Integer.

The executable tests establish the actual constructors on 64-bit Linux CPython
3.12.13 and on the 32-bit Rust target. They do not prove the vendor
implementations or exercise the Windows native pump handle path. The existing
Kani, Verus, and Miri evidence covers the stream state machines and native
ownership, not the candidate crates. The 32-bit Python extension was not built;
the conversion-overflow arm is executed through the Rust constructor and the
full-domain proptest, not through the Python seam on a 32-bit interpreter.

A pre-existing, representation-independent defect was observed: the control
pump hangs on a one-byte buffer in a pipe-to-pipe transfer on Linux, while
sizes 2 and above complete. The matrix drives one byte through consume and
through the Rust constructor, and starts the pump integration at size 2.

The trial adapters, the compiled Python matrix, the exact-message test, the
Wireframe clamp probe, the extension hashes, and the reproduction commands are
preserved in the
[evidence record](buffer-size-representation-audition-evidence.md).

## Wireframe frame-length workload

Wireframe issue #992 clamps a `usize` frame length to `64..=16 MiB` and
requires the legacy clamping semantics to survive consolidation. The candidate
crates can express that clamp:

- Deranged and Bounded Integer provide `new_saturating`, which matches the
  legacy clamp exactly.
- Nutype expresses it with a sanitizer.

The policies diverge on checked arithmetic. At the maximum frame length, the
legacy clamp plus `checked_add(1)` saturates to the maximum, and the nutype
sanitizer reproduces that, but deranged's and Bounded Integer's checked
addition preserve the range and return `None`. That is a rejection policy, not
the legacy clamping policy. Wireframe must therefore choose rejection versus
clamping explicitly; neither crate supplies a general numeric default, and
issue #992 can complete its separate consolidation without waiting for this
audition. The result was recorded on Wireframe #992 in
[the coordination comment](https://github.com/leynos/wireframe/issues/992#issuecomment-7486885168).

## Outcome

Retain the handwritten `BufferSize` wrapper. It is the smallest implementation,
has no dependencies, and owns the exact three-message, target-dependent
precedence. The candidates validate the range but lose the conversion detail;
reconstructing the production messages in an adapter duplicates the decision
the wrapper already makes. Deranged and Bounded Integer add a dependency with
no reduction in the using crate's surface; nutype adds a proc-macro dependency
chain and substantially more generated API for the same boundary. None improves
validation without changing behaviour or weakening the invariant, so no
candidate is adopted here.

## References

- [Issue #777](https://github.com/leynos/cuprum/issues/777)
- [Tracker #757](https://github.com/leynos/cuprum/issues/757)
- [Wireframe issue #992](https://github.com/leynos/wireframe/issues/992)
- [ExecPlan](execplans/issue-777-audition-validated-integer-crates-at-the-buffersize-boundary.md)
- [Evidence record](buffer-size-representation-audition-evidence.md)
- [`deranged` 0.5.9](https://crates.io/crates/deranged/0.5.9)
- [`bounded-integer` 0.6.2](https://crates.io/crates/bounded-integer/0.6.2)
- [`nutype` 0.8.0](https://crates.io/crates/nutype/0.8.0)
