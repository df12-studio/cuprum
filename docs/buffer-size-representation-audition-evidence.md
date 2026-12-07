# BufferSize audition evidence (issue 777)

Status: evidence record, 7 December 2026. The decision itself is recorded in the
[decision note](buffer-size-representation-audition.md).

This appendix preserves the trial adapters, the compiled Python boundary
matrix, the exact 32-bit message check, the Wireframe clamp probe, and the
measured results. The trial checkouts were temporary and are not part of the
maintained build; the candidate dependencies never entered the maintained Cargo
manifests or lockfile. The code below is the code that was run, so a reader can
reproduce each trial outside the maintained workspace.

## Trial setup

Each trial was a `git archive` copy of the delivery branch with its own Cargo
target directory and Python virtual environment. The candidate stanza was added
to `rust/cuprum-streams/Cargo.toml` with a caret requirement:

```toml
# deranged
deranged = "0.5.9"

# bounded-integer, const-generic form
bounded-integer = "0.6.2"

# nutype
nutype = "0.8.0"
```

The extension was built with
`maturin develop --manifest-path rust/cuprum-rust/Cargo.toml` using Rust 1.88.0
and CPython 3.12.13. Every trial kept the maintained `checked_buffer_size` and
`BufferSize` signatures.

## Adapters

### Handwritten control

```rust
/// Validate and convert a raw `buffer_size` into a bounded `usize`.
///
/// This is the pure decision core behind [`validate_buffer_size`]: it takes no
/// Python state and returns a stable, message-carrying error so it can be
/// property tested directly.
///
/// # Errors
/// Returns a stable error message when `buffer_size` is non-positive, overflows
/// `usize` on the target platform, or exceeds [`MAX_BUFFER_SIZE`].
fn checked_buffer_size(buffer_size: i64) -> Result<usize, &'static str> {
    if buffer_size <= 0 {
        return Err("buffer_size must be greater than zero");
    }
    let size = usize::try_from(buffer_size).map_err(|_| "buffer_size is too large")?;
    if size > MAX_BUFFER_SIZE {
        return Err("buffer_size exceeds the maximum permitted size");
    }
    Ok(size)
}

/// Validated positive buffer allocation size, capped at 1 GiB.
#[derive(Clone, Copy, Debug)]
pub struct BufferSize(usize);

impl BufferSize {
    /// Validate a buffer size supplied by the integration layer.
    ///
    /// # Errors
    /// Rejects non-positive sizes and sizes above the allocation cap.
    pub fn new(size: i64) -> Result<Self, &'static str> { checked_buffer_size(size).map(Self) }

    const fn value(self) -> usize { self.0 }
}
```

### Deranged

```rust
use deranged::RangedI64;
const MAX_BUFFER_SIZE_I64: i64 = MAX_BUFFER_SIZE as i64;

/// Validate and convert a raw `buffer_size` into a bounded `usize`.
///
/// # Errors
/// Returns a stable error message when `buffer_size` is non-positive, overflows
/// `usize` on the target platform, or exceeds [`MAX_BUFFER_SIZE`].
fn checked_buffer_size(buffer_size: i64) -> Result<usize, &'static str> {
    match RangedI64::<1, MAX_BUFFER_SIZE_I64>::new(buffer_size) {
        Some(size) => usize::try_from(size.get()).map_err(|_| "buffer_size is too large"),
        None => Err(classify_rejection(buffer_size)),
    }
}

/// Classify a rejected size with the production precedence.
///
/// The candidate reports one out-of-range outcome; this adapter restores the
/// non-positive, target-dependent conversion, and above-cap distinction the
/// Python boundary depends on.
fn classify_rejection(buffer_size: i64) -> &'static str {
    if buffer_size <= 0 {
        "buffer_size must be greater than zero"
    } else if usize::try_from(buffer_size).is_err() {
        "buffer_size is too large"
    } else {
        "buffer_size exceeds the maximum permitted size"
    }
}


/// Validated positive buffer allocation size, capped at 1 GiB.
#[derive(Clone, Copy, Debug)]
pub struct BufferSize(usize);

impl BufferSize {
    /// Validate a buffer size supplied by the integration layer.
    ///
    /// # Errors
    /// Rejects non-positive sizes, sizes that overflow `usize` on this target,
    /// and sizes above the allocation cap.
    pub fn new(size: i64) -> Result<Self, &'static str> { checked_buffer_size(size).map(Self) }

    const fn value(self) -> usize { self.0 }
}
```

### Bounded Integer, const-generic form

```rust
use bounded_integer::BoundedI64;
const MAX_BUFFER_SIZE_I64: i64 = MAX_BUFFER_SIZE as i64;

/// Validate and convert a raw `buffer_size` into a bounded `usize`.
///
/// # Errors
/// Returns a stable error message when `buffer_size` is non-positive, overflows
/// `usize` on the target platform, or exceeds [`MAX_BUFFER_SIZE`].
fn checked_buffer_size(buffer_size: i64) -> Result<usize, &'static str> {
    match BoundedI64::<1, MAX_BUFFER_SIZE_I64>::new(buffer_size) {
        Some(size) => usize::try_from(size.get()).map_err(|_| "buffer_size is too large"),
        None => Err(classify_rejection(buffer_size)),
    }
}

/// Classify a rejected size with the production precedence.
///
/// The candidate reports one out-of-range outcome; this adapter restores the
/// non-positive, target-dependent conversion, and above-cap distinction the
/// Python boundary depends on.
fn classify_rejection(buffer_size: i64) -> &'static str {
    if buffer_size <= 0 {
        "buffer_size must be greater than zero"
    } else if usize::try_from(buffer_size).is_err() {
        "buffer_size is too large"
    } else {
        "buffer_size exceeds the maximum permitted size"
    }
}


/// Validated positive buffer allocation size, capped at 1 GiB.
#[derive(Clone, Copy, Debug)]
pub struct BufferSize(usize);

impl BufferSize {
    /// Validate a buffer size supplied by the integration layer.
    ///
    /// # Errors
    /// Rejects non-positive sizes, sizes that overflow `usize` on this target,
    /// and sizes above the allocation cap.
    pub fn new(size: i64) -> Result<Self, &'static str> { checked_buffer_size(size).map(Self) }

    const fn value(self) -> usize { self.0 }
}
```

The `bounded_integer!` macro form was measured separately but was not used: it
expands 32 `unsafe` tokens into the using crate. See the decision note.

### Nutype

```rust
const MAX_BUFFER_SIZE_I64: i64 = MAX_BUFFER_SIZE as i64;

mod validated {
    //! Candidate representation kept private so no vendor type crosses the
    //! `cuprum-streams` boundary.

    use nutype::nutype;

    /// Positive buffer size bounded to the inclusive 1 GiB cap.
    #[nutype(
        const_fn,
        validate(greater_or_equal = 1, less_or_equal = crate::MAX_BUFFER_SIZE_I64),
        derive(Debug, Clone, Copy),
    )]
    pub(crate) struct BufferSizeRange(i64);
}

use validated::BufferSizeRange;

/// Validate and convert a raw `buffer_size` into a bounded `usize`.
///
/// # Errors
/// Returns a stable error message when `buffer_size` is non-positive, overflows
/// `usize` on the target platform, or exceeds [`MAX_BUFFER_SIZE`].
fn checked_buffer_size(buffer_size: i64) -> Result<usize, &'static str> {
    match BufferSizeRange::try_new(buffer_size) {
        Ok(size) => usize::try_from(size.into_inner()).map_err(|_| "buffer_size is too large"),
        Err(_) => Err(classify_rejection(buffer_size)),
    }
}

/// Classify a rejected size with the production precedence.
///
/// The candidate reports one out-of-range outcome; this adapter restores the
/// non-positive, target-dependent conversion, and above-cap distinction the
/// Python boundary depends on.
fn classify_rejection(buffer_size: i64) -> &'static str {
    if buffer_size <= 0 {
        "buffer_size must be greater than zero"
    } else if usize::try_from(buffer_size).is_err() {
        "buffer_size is too large"
    } else {
        "buffer_size exceeds the maximum permitted size"
    }
}


/// Validated positive buffer allocation size, capped at 1 GiB.
#[derive(Clone, Copy, Debug)]
pub struct BufferSize(usize);

impl BufferSize {
    /// Validate a buffer size supplied by the integration layer.
    ///
    /// # Errors
    /// Rejects non-positive sizes, sizes that overflow `usize` on this target,
    /// and sizes above the allocation cap.
    pub fn new(size: i64) -> Result<Self, &'static str> { checked_buffer_size(size).map(Self) }

    const fn value(self) -> usize { self.0 }
}
```

## Compiled Python boundary matrix

Every trial ran this module unchanged through `cuprum._rust_backend_native`:

```python
"""Audition the compiled buffer-size boundary for issue 777.

Every trial checkout runs this module unchanged. It calls
``cuprum._rust_backend_native`` directly, because the Python shim validates
``buffer_size`` itself and would hide the compiled behaviour this audition
compares. The expected classification mirrors the production precedence:
non-positive first, then target-dependent ``usize`` conversion overflow, then
the 1 GiB cap.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import os
import typing as typ
from pathlib import Path

import pytest

from cuprum.unittests._rust_stream_test_support import _OwnedDescriptor, _safe_close

if typ.TYPE_CHECKING:
    from types import ModuleType

_CAP = 1 << 30
_I64_MAX = (1 << 63) - 1
_I64_MIN = -(1 << 63)
_USIZE_MAX = (1 << (8 * ctypes.sizeof(ctypes.c_size_t))) - 1
_NON_POSITIVE = "buffer_size must be greater than zero"
_TOO_LARGE = "buffer_size is too large"
_ABOVE_CAP = "buffer_size exceeds the maximum permitted size"

_pump_unix_only = pytest.mark.skipif(
    os.name == "nt",
    reason="direct native pump needs the synchronous handle capability",
)


def _expected(value: int) -> str | None:
    if value <= 0:
        return _NON_POSITIVE
    if value > _USIZE_MAX:
        return _TOO_LARGE
    if value > _CAP:
        return _ABOVE_CAP
    return None


_REJECTIONS = [
    pytest.param(-1, id="negative_one"),
    pytest.param(-65536, id="negative_large"),
    pytest.param(_I64_MIN, id="i64_min"),
    pytest.param(0, id="zero"),
    pytest.param(_CAP + 1, id="cap_plus_one"),
    pytest.param(1 << 32, id="four_gib"),
    pytest.param(_I64_MAX, id="i64_max"),
]


@pytest.fixture(name="native_streams")
def fixture_native_streams() -> ModuleType:
    """Import the compiled native module in this trial's environment."""
    import importlib

    from cuprum import _rust_backend

    if not _rust_backend.is_available():
        pytest.skip("Rust extension is not installed.")
    return importlib.import_module("cuprum._rust_backend_native")


@pytest.mark.parametrize("value", _REJECTIONS)
def test_rejected_buffer_size_keeps_the_production_message(
    native_streams: ModuleType, value: int
) -> None:
    """Both native entry points report the exact production message."""
    expected = _expected(value)
    assert expected is not None, "the matrix must list only rejected values"
    with pytest.raises(ValueError) as excinfo:
        native_streams.rust_consume_stream(-1, buffer_size=value)
    assert str(excinfo.value) == expected, (
        f"consume({value}) must report {expected!r}, found {str(excinfo.value)!r}"
    )
    with pytest.raises(ValueError) as excinfo:
        native_streams.rust_pump_stream(-1, -1, buffer_size=value)
    assert str(excinfo.value) == expected, (
        f"pump({value}) must report {expected!r}, found {str(excinfo.value)!r}"
    )


def _feed_pipe(payload: bytes) -> int:
    """Write ``payload`` through a fresh pipe and return its read end."""
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, payload)
    finally:
        os.close(write_fd)
    return read_fd


@pytest.mark.parametrize(
    "buffer_size",
    [
        pytest.param(1, id="minimum"),
        pytest.param(65536, id="default"),
        pytest.param(_CAP, id="maximum"),
    ],
)
def test_accepted_size_consumes_real_bytes(
    native_streams: ModuleType, buffer_size: int
) -> None:
    """An accepted minimum, default, and maximum drive a real consume."""
    payload = b"audition-payload"
    reader_fd = _feed_pipe(payload)
    try:
        decoded = native_streams.rust_consume_stream(reader_fd, buffer_size=buffer_size)
    finally:
        _safe_close(reader_fd)
    assert decoded == payload.decode(), (
        f"buffer_size {buffer_size} must consume the whole payload"
    )


# The control pump hangs on a one-byte buffer on Linux, independently of the
# representation under audition, so the pump integration starts at the smallest
# transferable size. The one-byte minimum is still driven through consume and
# through the Rust constructor proptest.
@pytest.mark.parametrize(
    "buffer_size",
    [
        pytest.param(2, id="minimum-transferable"),
        pytest.param(65536, id="default"),
    ],
)
@_pump_unix_only
def test_accepted_size_pumps_real_bytes(
    native_streams: ModuleType, buffer_size: int
) -> None:
    """An accepted minimum and default drive a real pump transfer."""
    payload = b"audition-pump-payload"
    with contextlib.ExitStack() as stack:
        src_read = _feed_pipe(payload)
        stack.callback(_safe_close, src_read)
        sink_read, sink_write = os.pipe()
        stack.callback(_safe_close, sink_read)
        # The native pump adopts the writer, so only the native side may close
        # it. Disarming after the call keeps this owner from closing a number
        # that Rust released and another part of the process may have reused.
        sink = _OwnedDescriptor(sink_write)
        stack.callback(sink.close)
        try:
            moved = native_streams.rust_pump_stream(
                src_read, sink.fd, buffer_size=buffer_size
            )
        finally:
            sink.disarm()
        received = b""
        while chunk := os.read(sink_read, 64):
            received += chunk
    assert moved == len(payload), (
        f"buffer_size {buffer_size} must report every transferred byte"
    )
    assert received == payload, (
        f"buffer_size {buffer_size} must transfer the whole payload"
    )


def test_import_origin_is_this_trial_environment(
    native_streams: ModuleType,
) -> None:
    """Prove the extension loaded from this trial, not a stale wheel."""
    root = Path(os.environ["CUPRUM_AUDITION_ROOT"]).resolve()
    origin = Path(typ.cast("str", native_streams.__file__)).resolve()
    assert origin.is_relative_to(root), (
        f"native module must load from {root}, found {origin}"
    )
    digest = hashlib.sha256(origin.read_bytes()).hexdigest()
    print(f"native-origin={origin} sha256={digest}")
```

The matrix covered negative, zero, `i64::MIN`, `i64::MAX`, 4 GiB,
maximum-plus-one, and the accepted minimum, default, and maximum. It also
asserted the extension origin and printed its SHA-256.

## Exact 32-bit messages

The maintained boundary suite now contains one target-aware test in
`rust/cuprum-streams/src/buffer_size_tests.rs`:

- `rejects_the_usize_boundary_with_exact_messages` asserts on 32-bit that
  `u32::MAX` -> `buffer_size exceeds the maximum permitted size`,
  `u32::MAX + 1` -> `buffer_size is too large`, and `i64::MAX` ->
  `buffer_size is too large`; on 64-bit it asserts all three inputs ->
  `buffer_size exceeds the maximum permitted size`.

The maintained target-width tests ran on the maintained crate on the host and on
`i686-unknown-linux-musl` (six `buffer_size_tests` selected on each). The
trial checkouts used the earlier full suite, which predates this test, and a
standalone exact-message probe for each adapter. The probe crate contains the
adapter's `checked_buffer_size` and only its candidate dependency, avoiding the
trial crate's dev-dependencies. All probes passed three assertions on both
targets:

| Adapter         | `i686-unknown-linux-musl` | `x86_64-unknown-linux-gnu` |
| --------------- | ------------------------- | -------------------------- |
| Control         | 3/3 passed                | 3/3 passed                 |
| Deranged        | 3/3 passed                | 3/3 passed                 |
| Bounded Integer | 3/3 passed                | 3/3 passed                 |
| Nutype          | 3/3 passed                | 3/3 passed                 |

The probe driver is common; each crate adds its adapter's `checked_buffer_size`
from the sections above:

```rust
const MAX_BUFFER_SIZE: usize = 1 << 30;
const NON_POSITIVE: &str = "buffer_size must be greater than zero";
const TOO_LARGE: &str = "buffer_size is too large";
const ABOVE_CAP: &str = "buffer_size exceeds the maximum permitted size";

fn main() {
    let both = if cfg!(target_pointer_width = "32") {
        TOO_LARGE
    } else {
        ABOVE_CAP
    };
    for (value, expected) in [
        (i64::from(u32::MAX), ABOVE_CAP),
        (i64::from(u32::MAX) + 1, both),
        (i64::MAX, both),
    ] {
        assert_eq!(
            checked_buffer_size(value),
            Err(expected),
            "value {value}: expected {expected:?}",
        );
    }
    println!("ok 3");
}
```

Assemble each probe as follows, keeping exactly one `classify_rejection`
function (the candidate adapter block supplies it; the control does not need
it):

- **Control:** the handwritten `checked_buffer_size` block; the driver's
  `MAX_BUFFER_SIZE` is its only constant.
- **Deranged:** `use deranged::RangedI64;`, the adapter's
  `MAX_BUFFER_SIZE_I64`, and its `classify_rejection`.
- **Bounded Integer:** `use bounded_integer::BoundedI64;`, the adapter's
  `MAX_BUFFER_SIZE_I64`, and its `classify_rejection`.
- **Nutype:** `use nutype::nutype;`, the crate-level `MAX_BUFFER_SIZE_I64`,
  the `validated` module, and the adapter's `classify_rejection`; add
  `use validated::BufferSizeRange;` after the module. The module's
  `crate::MAX_BUFFER_SIZE_I64` resolves to the probe crate root.

The full trial suites already passed the full-domain
`buffer_size_tests::matches_bounds` proptest on `i686-unknown-linux-musl` with
each candidate constructor.

## Measured results

| Trial           | Origin (relative to trial root)       | Extension SHA-256                                                  |
| --------------- | ------------------------------------- | ------------------------------------------------------------------ |
| Control         | `cuprum/_rust_backend_native.abi3.so` | `acbbe9e8f935d41484e788efef75524ca48e24170b3aea9bf1a546e3e7190b47` |
| Deranged        | `cuprum/_rust_backend_native.abi3.so` | `24c352b6e6e1860f7056161e42011ca76b032e80bd8fb949f1d986d8ea9488f5` |
| Bounded Integer | `cuprum/_rust_backend_native.abi3.so` | `216fc3f03c14269840588c69fc228754104a25d4ac32233af558dfcecd905a6a` |
| Nutype          | `cuprum/_rust_backend_native.abi3.so` | `e277298528a20ba92ff9b7dc374342fc8e8de8c003d82d3f93696875a90ae984` |

The compiled Python matrix ran only on 64-bit Linux CPython 3.12.13; its
parameter list is fixed, so the 64-bit column is a deterministic observation.
The 32-bit column is not a Python observation. The maintained fixed rejection
tests (`rejects_zero_and_negative`, `rejects_values_above_the_cap`) and the
acceptance test (`accepts_boundary_values`) run on 32-bit, but they assert only
success or failure, not the message. The target-aware exact-message test and
probes cover 4 GiB and `i64::MAX`. The remaining 32-bit messages are
expectations from the production precedence; `matches_bounds` is a property
test over the `i64` domain and is not per-value evidence.

| Input                           | 64-bit fixed Python matrix | 32-bit basis                                                   |
| ------------------------------- | -------------------------- | -------------------------------------------------------------- |
| `-65536`, `-1`, `0`, `i64::MIN` | non-positive message       | fixed rejection test, no message asserted; message is expected |
| `1`, `1 GiB`                    | accepted                   | fixed acceptance test                                          |
| `65536`                         | accepted                   | expected accepted; no fixed 32-bit test                        |
| `1 GiB + 1`                     | above-cap message          | fixed rejection test, no message asserted; message is expected |
| 4 GiB                           | above-cap message          | exact-message test/probe: overflow message                     |
| `i64::MAX`                      | above-cap message          | exact-message test/probe: overflow message                     |

The pump matrix used buffer size 2 for the accepted minimum; size 1 is
exercised through consume and the Rust constructor because the control hangs at
a one-byte pipe-to-pipe pump transfer.

| Trial           | Rust tests       | Python matrix | Existing Python suites | 32-bit library tests |
| --------------- | ---------------- | ------------- | ---------------------- | -------------------- |
| Control         | 221 + 3 doctests | 13/13         | 209/209                | 220                  |
| Deranged        | 221 + 3 doctests | 13/13         | 209/209                | 220                  |
| Bounded Integer | 221 + 3 doctests | 13/13         | 209/209                | 220                  |
| Nutype          | 222 + 3 doctests | 13/13         | 209/209                | 221                  |

The nutype totals include one test generated by the macro. The full-suite and
32-bit totals predate the exact-message test; they are the runs used for the
Python integration and proptest evidence. The 32-bit runs included
`buffer_size_tests::matches_bounds` over the full `i64` domain.

## Wireframe clamp probe

```rust
use bounded_integer::BoundedUsize;
use deranged::RangedUsize;
use nutype::nutype;

const MIN: usize = 64;
const MAX: usize = 16 * 1024 * 1024;

#[nutype(
    sanitize(with = |raw: usize| raw.clamp(64, 16 * 1024 * 1024)),
    derive(Debug, Clone, Copy)
)]
struct Clamped(usize);

fn main() {
    println!("clamp: input baseline deranged bounded nutype");
    for value in [0, 63, 64, 65, MAX - 1, MAX, MAX + 1, usize::MAX] {
        let baseline = value.clamp(MIN, MAX);
        let deranged = RangedUsize::<MIN, MAX>::new_saturating(value).get();
        let bounded = BoundedUsize::<MIN, MAX>::new_saturating(value).get();
        let nutype = Clamped::new(value).into_inner();
        println!("{value} {baseline} {deranged} {bounded} {nutype}");
    }
    println!("checked_add(1): input baseline deranged bounded nutype");
    for value in [MIN, MAX - 1, MAX] {
        let baseline = value.checked_add(1).map(|n| n.clamp(MIN, MAX));
        let deranged = RangedUsize::<MIN, MAX>::new(value)
            .and_then(|n| n.checked_add(1))
            .map(|n| n.get());
        let bounded = BoundedUsize::<MIN, MAX>::new(value)
            .and_then(|n| n.checked_add(1))
            .map(|n| n.get());
        let nutype = Clamped::new(value)
            .into_inner()
            .checked_add(1)
            .map(|n| Clamped::new(n).into_inner());
        println!("{value} {baseline:?} {deranged:?} {bounded:?} {nutype:?}");
    }
}
```

Output on Rust 1.88.0:

```text
[build-limits] unicode_segmentation: waiting for a compile slot (2 ahead, 45s)
[build-limits] deranged: waiting for a compile slot (0 ahead, 45s)
[build-limits] cfg_if: waiting for a compile slot (1 ahead, 45s)
[build-limits] bounded_integer: waiting for a compile slot (3 ahead, 45s)
[build-limits] urlencoding: waiting for a compile slot (6 ahead, 45s)
[build-limits] build_script_build: waiting for a compile slot (4 ahead, 45s)
[build-limits] semver: waiting for a compile slot (5 ahead, 45s)
[build-limits] build_script_build: waiting for a compile slot (7 ahead, 45s)
[build-limits] unicode_ident: waiting for a compile slot (8 ahead, 45s)
[build-limits] unicode_ident: waiting for a compile slot (8 ahead, 90s)
[build-limits] cfg_if: waiting for a compile slot (1 ahead, 90s)
[build-limits] unicode_segmentation: waiting for a compile slot (2 ahead, 90s)
[build-limits] bounded_integer: waiting for a compile slot (3 ahead, 90s)
[build-limits] deranged: waiting for a compile slot (0 ahead, 90s)
[build-limits] urlencoding: waiting for a compile slot (6 ahead, 90s)
[build-limits] build_script_build: waiting for a compile slot (4 ahead, 90s)
[build-limits] semver: waiting for a compile slot (5 ahead, 90s)
[build-limits] build_script_build: waiting for a compile slot (7 ahead, 90s)
clamp: input baseline deranged bounded nutype
0 64 64 64 64
63 64 64 64 64
64 64 64 64 64
65 65 65 65 65
16777215 16777215 16777215 16777215 16777215
16777216 16777216 16777216 16777216 16777216
16777217 16777216 16777216 16777216 16777216
18446744073709551615 16777216 16777216 16777216 16777216
checked_add(1): input baseline deranged bounded nutype
64 Some(65) Some(65) Some(65) Some(65)
16777215 Some(16777216) Some(16777216) Some(16777216) Some(16777216)
16777216 Some(16777216) None None Some(16777216)
```

## Reproduction

The matrix module is not a maintained test. Reproduce it from this appendix into
`<trial>/cuprum/unittests/test_buffer_size_audition_boundary.py`, and apply
the candidate stanza and adapter from the sections above. The control needs no
adapter change.

```sh
# 1. Create a trial checkout.
git archive HEAD | tar -x -C <trial>

# 2. Apply the candidate stanza and adapter from this appendix, and save the
#    matrix module at cuprum/unittests/test_buffer_size_audition_boundary.py.

# 3. Build the extension in its own environment and target directory.
(cd <trial> && VIRTUAL_ENV=<venv> CARGO_TARGET_DIR=<target> \
  <venv>/bin/maturin develop --manifest-path rust/cuprum-rust/Cargo.toml)

# 4. Run the Rust boundary tests on both widths. The 32-bit arm needs the
#    target installed for the pinned toolchain.
(cd <trial>/rust && cargo test -p cuprum-streams --lib --all-features)
(cd <trial>/rust && cargo test -p cuprum-streams --lib \
  --target i686-unknown-linux-musl)

# 5. Run the compiled matrix. CUPRUM_AUDITION_ROOT is required by the origin
#    test, which asserts the extension is under this trial checkout. `-s`
#    prints the origin and SHA-256 line.
(cd <trial> && CUPRUM_AUDITION_ROOT=<trial> CUPRUM_REQUIRE_RUST_EXTENSION=1 \
  <venv>/bin/python -m pytest -s \
  cuprum/unittests/test_buffer_size_audition_boundary.py)

# 6. Run the existing boundary suites.
(cd <trial> && CUPRUM_AUDITION_ROOT=<trial> CUPRUM_REQUIRE_RUST_EXTENSION=1 \
  <venv>/bin/python -m pytest \
  cuprum/unittests/test_rust_streams.py \
  cuprum/unittests/test_rust_consume_stream.py \
  cuprum/unittests/test_rust_streams_boundary_property.py \
  cuprum/unittests/test_rust_streams_roundtrip_property.py \
  cuprum/unittests/test_rust_stream_native_order.py)

# 7. Build and run the exact-message probe with the adapter's
#    checked_buffer_size and the common driver above.
(cd <probe> && cargo run --target i686-unknown-linux-musl)
(cd <probe> && cargo run --target x86_64-unknown-linux-gnu)
```

## Limits

The Python seam was exercised on 64-bit Linux CPython 3.12.13; the 32-bit arm
was exercised through the Rust constructor and the full-domain proptest, not a
32-bit Python extension. The Windows native pump handle path was outside the
matrix. The existing Kani, Verus, and Miri evidence covers the stream state
machines and native ownership, not the candidate crates. The pre-existing
one-byte pump hang is recorded in the decision note.
