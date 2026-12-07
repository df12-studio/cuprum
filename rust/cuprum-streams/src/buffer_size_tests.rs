//! Boundary tests for `checked_buffer_size`.
//!
//! These pin the platform-boundary behaviour the fixed tests miss: every
//! non-positive value is rejected, every accepted value round-trips into a
//! `usize` at or below the cap, and out-of-range and over-cap values are
//! rejected with a stable message.

use proptest::prelude::*;

use crate::{MAX_BUFFER_SIZE, checked_buffer_size};

/// `MAX_BUFFER_SIZE` (1 GiB) expressed as `i64` for boundary construction.
/// Kept in sync with the library constant by [`cap_constant_matches_lib`].
const CAP: i64 = 1 << 30;

/// Reference implementation of the `checked_buffer_size` contract.
///
/// Encoded independently of the library function so [`matches_bounds`] can
/// compare the two directly across the full `i64` domain; the stable messages
/// mirror `checked_buffer_size` exactly.
fn expected_buffer_size_result(value: i64) -> Result<usize, &'static str> {
    if value <= 0 {
        return Err("buffer_size must be greater than zero");
    }
    let size = usize::try_from(value).map_err(|_| "buffer_size is too large")?;
    if size > MAX_BUFFER_SIZE {
        return Err("buffer_size exceeds the maximum permitted size");
    }
    Ok(size)
}

#[test]
fn cap_constant_matches_lib() {
    assert_eq!(usize::try_from(CAP), Ok(MAX_BUFFER_SIZE));
}

#[test]
fn rejects_zero_and_negative() {
    for value in [0_i64, -1, -65536, i64::MIN] {
        assert!(
            checked_buffer_size(value).is_err(),
            "{value} must be rejected",
        );
    }
}

#[test]
fn accepts_boundary_values() {
    assert_eq!(checked_buffer_size(1), Ok(1));
    assert_eq!(checked_buffer_size(CAP), Ok(MAX_BUFFER_SIZE));
}

#[test]
fn rejects_values_above_the_cap() {
    assert!(checked_buffer_size(CAP + 1).is_err());
    assert!(checked_buffer_size(i64::MAX).is_err());
}

/// The exact rejection message at the 32-bit `usize` conversion boundary.
///
/// `u32::MAX` fits a 32-bit `usize` and is rejected by the cap, while
/// `u32::MAX + 1` and `i64::MAX` do not fit and report conversion overflow
/// first. These values separate the two "too large" outcomes that a range
/// validator alone would collapse.
#[cfg(target_pointer_width = "32")]
#[test]
fn rejects_the_32_bit_usize_boundary_with_exact_messages() {
    assert_eq!(
        checked_buffer_size(i64::from(u32::MAX)),
        Err("buffer_size exceeds the maximum permitted size"),
        "u32::MAX fits a 32-bit usize and must be rejected by the cap",
    );
    assert_eq!(
        checked_buffer_size(i64::from(u32::MAX) + 1),
        Err("buffer_size is too large"),
        "u32::MAX plus one does not fit a 32-bit usize and must report overflow",
    );
    assert_eq!(
        checked_buffer_size(i64::MAX),
        Err("buffer_size is too large"),
        "i64::MAX does not fit a 32-bit usize and must report overflow",
    );
}

/// The exact rejection message at the 64-bit `usize` conversion boundary.
///
/// All three values fit a 64-bit `usize`, so the cap decides every rejection;
/// none reaches the conversion-overflow message.
#[cfg(target_pointer_width = "64")]
#[test]
fn rejects_the_64_bit_usize_boundary_with_exact_messages() {
    assert_eq!(
        checked_buffer_size(i64::from(u32::MAX)),
        Err("buffer_size exceeds the maximum permitted size"),
        "u32::MAX fits a 64-bit usize and must be rejected by the cap",
    );
    assert_eq!(
        checked_buffer_size(i64::from(u32::MAX) + 1),
        Err("buffer_size exceeds the maximum permitted size"),
        "u32::MAX plus one fits a 64-bit usize and must be rejected by the cap",
    );
    assert_eq!(
        checked_buffer_size(i64::MAX),
        Err("buffer_size exceeds the maximum permitted size"),
        "i64::MAX fits a 64-bit usize and must be rejected by the cap",
    );
}

proptest! {
    #![proptest_config(crate::miri_proptest_config())]

    /// `checked_buffer_size` matches the reference contract across the full
    /// `i64` domain, returning the same value or the same stable message.
    #[test]
    fn matches_bounds(value in any::<i64>()) {
        prop_assert_eq!(checked_buffer_size(value), expected_buffer_size_result(value));
    }
}
