//! Regression coverage for the decoder's linear-time contract.
//!
//! `rust_consume_stream` exposes the decoder to lower-trust bytes, so a
//! malformed chunk is adversarial input rather than a programming error. The
//! `encoding_rs` engine decodes each byte at most once per call and retains
//! only the incomplete tail; the wrapper must not reintroduce a rescan or copy
//! the whole read per retry. An implementation that re-validated the remaining
//! buffer per replacement would grow quadratically, turning one buffered read
//! of invalid UTF-8 into a CPU-exhaustion vector.
//!
//! Timing is never exact, so these tests compare the *minimum* of several
//! repeats and allow a generous ratio bound. Near-linear decoding of eight
//! times the input stays far below that bound, while the quadratic regression
//! this guards against would exceed it by a wide margin. The input slice is
//! passed directly and the empty output `String` is created outside the timed
//! region, so the measurement excludes the input copy the previous decoder
//! required. These tests compile out under Miri and Kani, where wall-clock
//! measurement is meaningless.

use std::time::{Duration, Instant};

use rstest::rstest;

use crate::{
    BufferSize,
    consume_tests::{ScriptedReader, Step},
    consume_with_reader,
    utf8::{ReservationCap, Utf8ReplacementDecoder},
};

/// Small input size, in bytes.
const SMALL_INPUT: usize = 32 * 1024;

/// Large input size: eight times [`SMALL_INPUT`].
const LARGE_INPUT: usize = SMALL_INPUT * 8;

/// Repeats per measurement; the minimum is the least noisy estimate.
const REPEATS: usize = 5;

/// Upper bound on the large/small time ratio. Linear growth is `8`; the
/// quadratic regression this test guards against is about `64`.
const MAX_RATIO: u32 = 24;

/// Floor for the small measurement so a fast machine cannot turn the ratio
/// into a division by a near-zero duration.
const FLOOR: Duration = Duration::from_micros(250);

/// Malformed payload shapes that stress distinct decoder paths.
#[derive(Clone, Copy, Debug)]
enum Workload {
    /// Every byte is invalid on its own.
    AllInvalid,
    /// A valid ASCII byte between invalid bytes.
    AlternatingAscii,
    /// Repeated truncated three-byte leads: each `E2 82` pair ends at a new
    /// lead byte, so every second byte forces another replacement.
    TruncatedThreeByte,
    /// Lone continuation bytes, invalid without a preceding lead.
    LoneContinuation,
}

impl Workload {
    /// Build `len` bytes of this workload.
    fn build(self, len: usize) -> Vec<u8> {
        match self {
            Self::AllInvalid => vec![0xff; len],
            Self::AlternatingAscii => (0..len)
                .map(|index| if index & 1 == 0 { b'a' } else { 0xff })
                .collect(),
            Self::TruncatedThreeByte => (0..len)
                .map(|index| if index & 1 == 0 { 0xe2 } else { 0x82 })
                .collect(),
            Self::LoneContinuation => vec![0x80; len],
        }
    }
}

/// Decode `input` once as a final chunk and return the measured duration.
///
/// The lossy-decoding assertion runs after the clock stops so it cannot
/// flatter or penalize the measurement.
fn decode_once(input: &[u8]) -> Duration {
    let mut output = String::new();
    let mut decoder = match Utf8ReplacementDecoder::new(ReservationCap::UNLIMITED) {
        Ok(decoder) => decoder,
        Err(error) => panic!("scaling scratch must allocate: {error}"),
    };
    let start = Instant::now();
    if let Err(error) = decoder.decode(input, &mut output) {
        panic!("scaling input must decode: {error}");
    }
    if let Err(error) = decoder.finish(&mut output) {
        panic!("scaling input must finalize: {error}");
    }
    let elapsed = start.elapsed();

    assert_eq!(
        output,
        String::from_utf8_lossy(input).into_owned(),
        "decoded output must match lossy decoding"
    );
    elapsed
}

/// Minimum of [`REPEATS`] decode timings for `input`.
fn minimum_elapsed(input: &[u8]) -> Duration {
    (1..REPEATS).fold(decode_once(input), |minimum, _| {
        minimum.min(decode_once(input))
    })
}

/// Assert that measuring `workload` at both sizes stays within the ratio bound.
fn assert_near_linear(workload: Workload, measure: fn(&[u8]) -> Duration, failure: &str) {
    let small = workload.build(SMALL_INPUT);
    let large = workload.build(LARGE_INPUT);

    let small_elapsed = measure(&small).max(FLOOR);
    let large_elapsed = measure(&large);
    let bound = small_elapsed.saturating_mul(MAX_RATIO);

    assert!(
        large_elapsed <= bound,
        "{workload:?}: {LARGE_INPUT} bytes took {large_elapsed:?} against a {SMALL_INPUT}-byte \
         baseline of {small_elapsed:?} (bound {MAX_RATIO}x); {failure}"
    );
}

#[rstest]
#[case::all_invalid(Workload::AllInvalid)]
#[case::alternating_ascii(Workload::AlternatingAscii)]
#[case::truncated_three_byte(Workload::TruncatedThreeByte)]
#[case::lone_continuation(Workload::LoneContinuation)]
fn malformed_input_decodes_in_near_linear_time(#[case] workload: Workload) {
    assert_near_linear(
        workload,
        minimum_elapsed,
        "the decoder may have regressed to quadratic work",
    );
}

/// Decode `payload` one byte per call into a pre-sized output.
///
/// The output is reserved before the clock starts so allocator growth is not
/// attributed to the decoder.
fn decode_in_single_bytes(payload: &[u8]) -> Duration {
    let mut decoder = match Utf8ReplacementDecoder::new(ReservationCap::UNLIMITED) {
        Ok(decoder) => decoder,
        Err(error) => panic!("scaling scratch must allocate: {error}"),
    };
    let mut output = String::with_capacity(payload.len().saturating_mul(3));
    let start = Instant::now();
    for byte in payload {
        if let Err(error) = decoder.decode(std::slice::from_ref(byte), &mut output) {
            panic!("single-byte input must decode: {error}");
        }
    }
    if let Err(error) = decoder.finish(&mut output) {
        panic!("single-byte input must finalize: {error}");
    }
    let elapsed = start.elapsed();

    assert_eq!(
        output,
        String::from_utf8_lossy(payload).into_owned(),
        "single-byte decoding must match the lossy oracle"
    );
    elapsed
}

/// Minimum of [`REPEATS`] single-byte decode timings for `payload`.
fn minimum_single_byte_elapsed(payload: &[u8]) -> Duration {
    (1..REPEATS).fold(decode_in_single_bytes(payload), |minimum, _| {
        minimum.min(decode_in_single_bytes(payload))
    })
}

/// Repeated one-byte decoder calls must not make page work quadratic.
///
/// `decode_to_string` exposes all spare `String` capacity to `encoding_rs`'s
/// per-page initialization, so short reads would repeatedly prepare an
/// ever-larger range. The wrapper's bounded output scratch keeps each call's
/// page work constant.
#[rstest]
#[case::all_invalid(Workload::AllInvalid)]
#[case::alternating_ascii(Workload::AlternatingAscii)]
fn repeated_single_byte_reads_decode_in_near_linear_time(#[case] workload: Workload) {
    assert_near_linear(
        workload,
        minimum_single_byte_elapsed,
        "the output scratch may have regressed to quadratic page work",
    );
}

/// One buffered read of a large all-invalid payload decodes to completion.
///
/// This drives the same `consume_with_reader` loop the exported entry point
/// uses, so the threat model is exercised end to end: a single read supplies
/// the whole malformed chunk, and the decoder must finish without per-byte
/// rescans of the buffer.
#[test]
fn consume_with_reader_decodes_one_large_malformed_read() {
    let payload = Workload::AllInvalid.build(LARGE_INPUT);
    let expected = String::from_utf8_lossy(&payload).into_owned();
    let mut reader =
        ScriptedReader::with_buffer_size([Step::Bytes(payload.clone())], payload.len());

    let output = consume_with_reader(
        |buffer| reader.read(buffer),
        BufferSize(payload.len()),
        "scaling-test",
    )
    .expect("one buffered read of invalid UTF-8 must decode");

    assert_eq!(output, expected);
    assert_eq!(
        reader.calls(),
        2,
        "the loop must issue one payload read and one EOF read"
    );
}
