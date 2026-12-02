//! Named vectors, split matrices, property tests, and retry checks for the
//! incremental UTF-8 replacement decoder.
//!
//! The named rows pin the `CPython` `errors="replace"` output for each
//! replacement category; the split matrices cross every partition of the
//! bounded rows against those expectations and against
//! `String::from_utf8_lossy`; and the property tests generalize the same
//! oracle over arbitrary bytes and chunk boundaries. The capped tests force
//! `OutputFull` returns to prove the retry loop makes bounded progress.

use encoding_rs::CoderResult;
use proptest::prelude::*;
use rstest::rstest;

use super::{DecodeStep, Utf8ReplacementDecoder, classify_decode, decode_chunks};

fn split_input_at_points<'input>(input: &'input [u8], split_points: &[usize]) -> Vec<&'input [u8]> {
    let mut sorted_points = split_points
        .iter()
        .map(|point| (*point).min(input.len()))
        .collect::<Vec<_>>();
    sorted_points.sort_unstable();
    sorted_points.dedup();

    let mut chunks = Vec::new();
    let mut offset = 0_usize;
    let mut remainder = input;
    for split_point in sorted_points {
        let (chunk, next_remainder) = remainder.split_at(split_point.saturating_sub(offset));
        chunks.push(chunk);
        remainder = next_remainder;
        offset = split_point;
    }
    chunks.push(remainder);
    chunks
}

/// One named byte sequence with its pinned `CPython` replacement output.
struct NamedInput {
    name: &'static str,
    bytes: &'static [u8],
    expected: &'static str,
}

/// Run of invalid bytes: every byte is its own replacement.
///
/// The exhaustive split matrices decode every partition of every named row, so
/// their cost grows quadratically in row length: a 512-byte row would make the
/// two-split matrix alone perform 131,841 decodes, and that matrix also runs
/// under Miri. This row therefore stays short, while [`LONG_INVALID_RUN`]
/// supplies long-run coverage to the single-shot test only. Long-run scaling is
/// pinned natively by `utf8_scaling_tests.rs`, which is compiled out under
/// Miri.
const INVALID_RUN: [u8; 8] = [0xff; 8];

/// Borrowed form of [`INVALID_RUN`] for the named-row table.
const INVALID_RUN_SLICE: &[u8] = &INVALID_RUN;

/// Long run of invalid bytes for the single-shot oracle comparison.
const LONG_INVALID_RUN: [u8; 512] = [0xff; 512];

/// Named byte sequences that pin each `CPython` replacement and boundary path.
///
/// The overlong, surrogate, and beyond-maximum scalars are rejected by every
/// conforming UTF-8 decoder. The trailing-truncation rows pin the EOF
/// replacement path, the BOM rows pin that a leading or mid-stream BOM is
/// preserved as U+FEFF, and the valid scalars pin that neighbouring malformed
/// rows did not widen replacement onto well-formed input.
const NAMED_INPUTS: &[NamedInput] = &[
    NamedInput {
        name: "valid_two_byte",
        bytes: b"na\xC3\xAFve",
        expected: "na\u{EF}ve",
    },
    NamedInput {
        name: "valid_three_byte",
        bytes: b"snow \xE2\x98\x83",
        expected: "snow \u{2603}",
    },
    NamedInput {
        name: "valid_four_byte",
        bytes: b"grin \xF0\x9F\x98\x80",
        expected: "grin \u{1F600}",
    },
    NamedInput {
        name: "lone_continuation_run",
        bytes: b"\x80\x80\x80",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    NamedInput {
        name: "c2_7f",
        bytes: b"\xC2\x7F",
        expected: "\u{FFFD}\u{7F}",
    },
    NamedInput {
        name: "overlong_two_byte",
        bytes: b"\xC0\x80",
        expected: "\u{FFFD}\u{FFFD}",
    },
    NamedInput {
        name: "overlong_three_byte",
        bytes: b"\xE0\x80\x80",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    NamedInput {
        name: "overlong_four_byte",
        bytes: b"\xF0\x80\x80\x80",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    NamedInput {
        name: "surrogate_ed_a0_80",
        bytes: b"\xED\xA0\x80",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    NamedInput {
        name: "surrogate_ed_bf_bf",
        bytes: b"\xED\xBF\xBF",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    NamedInput {
        name: "above_max_scalar",
        bytes: b"\xF4\x90\x80\x80",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    NamedInput {
        name: "truncated_two_byte_eof",
        bytes: b"ok\xC2",
        expected: "ok\u{FFFD}",
    },
    NamedInput {
        name: "truncated_three_byte_lead_eof",
        bytes: b"ok\xE2",
        expected: "ok\u{FFFD}",
    },
    NamedInput {
        name: "truncated_three_byte_eof",
        bytes: b"ok\xE2\x82",
        expected: "ok\u{FFFD}",
    },
    NamedInput {
        name: "truncated_four_byte_eof",
        bytes: b"ok\xF0\x9F\x98",
        expected: "ok\u{FFFD}",
    },
    NamedInput {
        name: "leading_bom",
        bytes: b"\xEF\xBB\xBFhello",
        expected: "\u{FEFF}hello",
    },
    NamedInput {
        name: "midstream_bom",
        bytes: b"abc\xEF\xBB\xBFdef",
        expected: "abc\u{FEFF}def",
    },
    NamedInput {
        name: "split_bom",
        bytes: b"\xEF\xBB\xBF",
        expected: "\u{FEFF}",
    },
    NamedInput {
        name: "invalid_run",
        bytes: INVALID_RUN_SLICE,
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}\u{FFFD}\u{FFFD}\u{FFFD}\u{FFFD}\u{FFFD}",
    },
];

#[test]
fn named_sequences_match_cpython_replace_expectations() {
    for case in NAMED_INPUTS {
        let output = decode_chunks(&[case.bytes], true).expect("named case must decode");
        assert_eq!(
            output, case.expected,
            "{}: pinned CPython output",
            case.name
        );
        assert_eq!(
            output,
            String::from_utf8_lossy(case.bytes).into_owned(),
            "{}: from_utf8_lossy oracle",
            case.name
        );
    }

    let long_output =
        decode_chunks(&[LONG_INVALID_RUN.as_slice()], true).expect("long invalid run must decode");
    assert_eq!(
        long_output,
        String::from_utf8_lossy(&LONG_INVALID_RUN).into_owned(),
        "long_invalid_run: from_utf8_lossy oracle"
    );
}

#[test]
fn every_split_point_matches_cpython_expectations() {
    for case in NAMED_INPUTS {
        for split in 0..=case.bytes.len() {
            let (left, right) = case.bytes.split_at(split);
            let output = decode_chunks(&[left, right], true).expect("split chunks must decode");
            assert_eq!(
                output, case.expected,
                "{}: two-chunk split at {split}",
                case.name
            );
        }
    }
}

#[test]
fn every_two_split_partition_matches_cpython_expectations() {
    for case in NAMED_INPUTS {
        for first in 0..=case.bytes.len() {
            for second in first..=case.bytes.len() {
                let (left, rest) = case.bytes.split_at(first);
                let (middle, right) = rest.split_at(second - first);
                let output =
                    decode_chunks(&[left, middle, right], true).expect("split chunks must decode");
                assert_eq!(
                    output, case.expected,
                    "{}: three-chunk splits at {first},{second}",
                    case.name
                );
            }
        }
    }
}

#[test]
fn single_byte_chunks_match_cpython_expectations() {
    for case in NAMED_INPUTS {
        let chunks: Vec<&[u8]> = case.bytes.chunks(1).collect();
        let output = decode_chunks(&chunks, true).expect("generated chunks must decode");
        assert_eq!(output, case.expected, "{}: single-byte chunks", case.name);
    }
}

#[test]
fn empty_chunks_and_empty_input_add_nothing() {
    assert_eq!(
        decode_chunks(&[], true).expect("empty final input"),
        "",
        "empty final input"
    );
    assert_eq!(
        decode_chunks(&[], false).expect("empty non-final input"),
        "",
        "empty non-final input"
    );
    assert_eq!(
        decode_chunks(&[b"".as_slice(), b"abc".as_slice(), b"".as_slice()], true)
            .expect("empty chunks around content must decode"),
        "abc",
        "empty chunks around content add nothing"
    );
    assert_eq!(
        decode_chunks(&[b"abc".as_slice(), b"".as_slice()], false)
            .expect("trailing empty chunk must decode"),
        "abc",
        "a trailing empty non-final chunk does not finalize"
    );
}

#[test]
fn non_final_decoding_defers_an_incomplete_tail() {
    for case in NAMED_INPUTS {
        for split in 0..=case.bytes.len() {
            let (left, right) = case.bytes.split_at(split);
            let unfinished =
                decode_chunks(&[left, right], false).expect("split chunks must decode");
            let finished = decode_chunks(&[left, right], true).expect("split chunks must decode");

            assert_eq!(finished, case.expected, "{}: split at {split}", case.name);
            assert!(
                finished.starts_with(unfinished.as_str()),
                "{}: finalization may only append, split at {split}",
                case.name
            );
            let suffix = finished
                .strip_prefix(unfinished.as_str())
                .expect("a successful finalization must extend the unfinished output");
            assert!(
                suffix.is_empty() || suffix == "\u{FFFD}",
                "{}: finalization may add at most one replacement, split at {split}, added \
                 {suffix:?}",
                case.name
            );
        }
    }
}

fn incomplete_tail_strategy() -> impl Strategy<Value = Vec<u8>> {
    prop_oneof![
        Just(vec![0xc2]),
        Just(vec![0xdf]),
        Just(vec![0xe0, 0xa0]),
        Just(vec![0xe1, 0x80]),
        Just(vec![0xef, 0xbf]),
        Just(vec![0xf0, 0x90, 0x80]),
        Just(vec![0xf1, 0x80, 0x80]),
        Just(vec![0xf4, 0x8f, 0xbf]),
    ]
}

proptest! {
    #![proptest_config(crate::miri_proptest_config())]

    #[test]
    fn single_chunk_matches_from_utf8_lossy(input in any::<Vec<u8>>()) {
        let output = decode_chunks(&[input.as_slice()], true).expect("generated input must decode");

        prop_assert_eq!(output, String::from_utf8_lossy(&input).into_owned());
    }

    #[test]
    fn chunked_decoding_matches_from_utf8_lossy(
        input in any::<Vec<u8>>(),
        split_points in prop::collection::vec(0_usize..256, 0..32),
    ) {
        let chunks = split_input_at_points(&input, &split_points);
        let output = decode_chunks(&chunks, true).expect("generated chunks must decode");

        prop_assert_eq!(output, String::from_utf8_lossy(&input).into_owned());
    }

    #[test]
    fn incomplete_sequences_are_deferred_until_final_chunk(
        prefix in any::<String>(),
        tail in incomplete_tail_strategy(),
    ) {
        let mut input = prefix.into_bytes();
        input.extend_from_slice(&tail);
        let prefix_len = input.len() - tail.len();
        let (valid_prefix, _) = input.split_at(prefix_len);

        let deferred = decode_chunks(&[input.as_slice()], false).expect("deferred input must decode");
        prop_assert_eq!(deferred, String::from_utf8_lossy(valid_prefix).into_owned());

        let finalized = decode_chunks(&[input.as_slice()], true).expect("generated input must decode");
        prop_assert_eq!(finalized, String::from_utf8_lossy(&input).into_owned());
    }
}

#[rstest]
#[case::all_invalid(b"\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF")]
#[case::alternating(b"a\xFFa\xFFa\xFFa\xFF")]
#[case::truncated_leads(b"\xE2\x82\xE2\x82\xE2\x82\xE2\x82")]
#[case::multibyte(b"\xF0\x9F\x8C\xB1\xF0\x9F\x98\x80\xF0\x9F\x8C\xB1\xF0\x9F\x98\x80")]
fn capped_reservations_retry_and_match_the_oracle(#[case] input: &[u8]) {
    for cap in [4_usize, 5, 7] {
        let mut decoder =
            Utf8ReplacementDecoder::with_reservation_cap(cap).expect("test scratch must allocate");
        let mut output = String::new();
        decoder
            .decode(input, &mut output)
            .expect("capped decoding must finish");
        let retries = decoder.retries();
        decoder
            .finish(&mut output)
            .expect("capped finalization must finish");

        assert_eq!(
            output,
            String::from_utf8_lossy(input).into_owned(),
            "cap {cap}: capped output must match the lossy oracle"
        );
        assert!(
            retries > 0,
            "cap {cap}: the capped reservation must force at least one retry"
        );
        assert!(
            retries <= input.len().saturating_add(4),
            "cap {cap}: {retries} retries must stay linear in {} input bytes",
            input.len()
        );
    }
}

#[test]
fn an_output_full_retry_without_progress_is_a_stall() {
    assert_eq!(
        classify_decode(&CoderResult::InputEmpty, 1, 0).expect("input-empty must finish"),
        DecodeStep::Finished,
        "InputEmpty must finish the stream"
    );
    assert_eq!(
        classify_decode(&CoderResult::OutputFull, 1, 0).expect("a reading retry must progress"),
        DecodeStep::Retried,
        "OutputFull with input consumed must retry"
    );
    assert_eq!(
        classify_decode(&CoderResult::OutputFull, 0, 3).expect("a writing retry must progress"),
        DecodeStep::Retried,
        "producing output without consuming input is still progress"
    );
    assert!(
        matches!(
            classify_decode(&CoderResult::OutputFull, 0, 0),
            Err(crate::PumpError::DecoderStalled)
        ),
        "a retry that neither reads nor writes must surface as a stall"
    );
}
