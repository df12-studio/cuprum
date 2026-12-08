//! Platform-independent tests for the shared [`consume_with_reader`] loop.
//!
//! The descriptor-backed snapshots in `consume_snapshot_tests` only run on
//! Unix. Driving the shared loop through a scripted read closure lets these
//! cases run on every platform and pin read boundaries exactly, including a
//! mid-stream read error that a real pipe cannot produce on demand.

use std::{collections::VecDeque, io};

use rstest::rstest;

use crate::{BufferSize, consume_with_reader, consume_with_reader_capped, errors::PumpError};

/// One scripted outcome of the read closure.
pub(crate) enum Step {
    Bytes(Vec<u8>),
    Fail(io::ErrorKind),
}

/// Scripted reader that records how often the loop called it.
pub(crate) struct ScriptedReader {
    steps: VecDeque<Step>,
    pending: Vec<u8>,
    calls: usize,
    buffer_size: usize,
}

impl ScriptedReader {
    /// Script the reader with the default eight-byte read size.
    pub(crate) fn new(steps: impl IntoIterator<Item = Step>) -> Self {
        Self::with_buffer_size(steps, 8)
    }

    /// Script the reader with a maximum number of bytes returned per read.
    ///
    /// A scripted payload larger than `buffer_size` is served across several
    /// reads, so callers can pin short-read behaviour without scripting every
    /// fragment by hand.
    pub(crate) fn with_buffer_size(
        steps: impl IntoIterator<Item = Step>,
        buffer_size: usize,
    ) -> Self {
        Self {
            steps: steps.into_iter().collect(),
            pending: Vec::new(),
            calls: 0,
            buffer_size,
        }
    }

    /// Serve the next scripted step, reporting EOF once the script runs out.
    pub(crate) fn read(&mut self, buffer: &mut [u8]) -> Result<usize, PumpError> {
        self.calls += 1;
        if self.pending.is_empty() {
            match self.steps.pop_front() {
                None => return Ok(0),
                Some(Step::Fail(kind)) => return Err(PumpError::from(io::Error::from(kind))),
                Some(Step::Bytes(bytes)) => self.pending = bytes,
            }
        }
        self.take_pending(buffer)
    }

    /// Return how many times the consume loop called the reader.
    pub(crate) const fn calls(&self) -> usize { self.calls }

    /// Copy the next bounded slice of the pending payload into `buffer`.
    fn take_pending(&mut self, buffer: &mut [u8]) -> Result<usize, PumpError> {
        let take = self.pending.len().min(buffer.len()).min(self.buffer_size);
        let target = buffer
            .get_mut(..take)
            .ok_or(PumpError::BufferRangeExceeded)?;
        let source = self
            .pending
            .get(..take)
            .ok_or(PumpError::BufferRangeExceeded)?;
        target.copy_from_slice(source);
        self.pending.drain(..take);
        Ok(take)
    }
}

/// Decode through the shared loop with the default test buffer size.
fn consume(reader: &mut ScriptedReader) -> Result<String, PumpError> {
    consume_with_buffer(reader, 8)
}

/// Decode through the shared loop with an explicit scratch buffer size.
fn consume_with_buffer(
    reader: &mut ScriptedReader,
    buffer_size: usize,
) -> Result<String, PumpError> {
    consume_with_reader(
        |buffer| reader.read(buffer),
        BufferSize(buffer_size),
        "test",
    )
}

/// Decode through the shared loop with a forced output-capacity cap.
fn consume_capped(
    reader: &mut ScriptedReader,
    buffer_size: usize,
    reservation_cap: usize,
) -> Result<(String, usize), PumpError> {
    consume_with_reader_capped(
        |buffer| reader.read(buffer),
        BufferSize(buffer_size),
        "test",
        reservation_cap,
    )
}

/// Named payloads crossing valid and malformed UTF-8 categories.
/// One named stream payload and its expected replacement output.
struct StreamCase {
    name: &'static str,
    payload: &'static [u8],
    expected: &'static str,
}

const STREAM_VECTORS: &[StreamCase] = &[
    StreamCase {
        name: "valid_two_byte",
        payload: b"na\xC3\xAFve",
        expected: "na\u{EF}ve",
    },
    StreamCase {
        name: "valid_three_byte",
        payload: b"snow \xE2\x98\x83",
        expected: "snow \u{2603}",
    },
    StreamCase {
        name: "valid_four_byte",
        payload: b"grin \xF0\x9F\x98\x80",
        expected: "grin \u{1F600}",
    },
    StreamCase {
        name: "lone_continuation",
        payload: b"\x80\x80\x80",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    StreamCase {
        name: "overlong_two_byte",
        payload: b"\xC0\x80",
        expected: "\u{FFFD}\u{FFFD}",
    },
    StreamCase {
        name: "surrogate",
        payload: b"\xED\xA0\x80",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    StreamCase {
        name: "above_max_scalar",
        payload: b"\xF4\x90\x80\x80",
        expected: "\u{FFFD}\u{FFFD}\u{FFFD}\u{FFFD}",
    },
    StreamCase {
        name: "truncated_two_byte",
        payload: b"ok\xC2",
        expected: "ok\u{FFFD}",
    },
    StreamCase {
        name: "truncated_three_byte_lead",
        payload: b"ok\xE2",
        expected: "ok\u{FFFD}",
    },
    StreamCase {
        name: "truncated_four_byte",
        payload: b"ok\xF0\x9F\x98",
        expected: "ok\u{FFFD}",
    },
    StreamCase {
        name: "leading_bom",
        payload: b"\xEF\xBB\xBFhello",
        expected: "\u{FEFF}hello",
    },
    StreamCase {
        name: "midstream_bom",
        payload: b"abc\xEF\xBB\xBFdef",
        expected: "abc\u{FEFF}def",
    },
];

#[rstest]
#[case::empty_stream(&[], "")]
#[case::two_byte_sequence_split(&[b"na\xC3".as_slice(), b"\xAFve"], "naïve")]
#[case::four_byte_sequence_split_three_ways(
    &[b"\xF0".as_slice(), b"\x9F\x98", b"\x80"],
    "\u{1F600}"
)]
#[case::invalid_byte_between_reads(&[b"a\xFF".as_slice(), b"b"], "a\u{FFFD}b")]
#[case::incomplete_sequence_at_eof(&[b"ok".as_slice(), b"\xE2\x82"], "ok\u{FFFD}")]
fn decodes_across_read_boundaries(#[case] chunks: &[&[u8]], #[case] expected: &str) {
    let mut reader = ScriptedReader::new(chunks.iter().map(|chunk| Step::Bytes(chunk.to_vec())));

    let output = consume(&mut reader).expect("scripted reads must decode");

    assert_eq!(
        output, expected,
        "default read size must decode the scripted chunks"
    );
}

/// Decode one payload partition at one read size and check its bookkeeping.
fn assert_split_decodes(case: &StreamCase, split: usize, buffer_size: usize) {
    let (left, right) = case.payload.split_at(split);
    let steps = [left, right]
        .into_iter()
        .filter(|chunk| !chunk.is_empty())
        .map(|chunk| Step::Bytes(chunk.to_vec()));
    let mut reader = ScriptedReader::with_buffer_size(steps, buffer_size);

    let output = match consume_with_buffer(&mut reader, buffer_size) {
        Ok(output) => output,
        Err(error) => panic!(
            "{}: split {split}, buffer {buffer_size}: {error}",
            case.name
        ),
    };

    assert_eq!(
        output, case.expected,
        "{}: split {split}, buffer {buffer_size}",
        case.name
    );
    assert_eq!(
        reader.calls,
        left.len().div_ceil(buffer_size) + right.len().div_ceil(buffer_size) + 1,
        "{}: split {split}, buffer {buffer_size} read count",
        case.name
    );
    assert!(
        reader.steps.is_empty() && reader.pending.is_empty(),
        "{}: split {split}, buffer {buffer_size} must consume every scripted byte",
        case.name
    );
}

#[test]
fn every_nonempty_split_decodes_across_configured_reads() {
    for case in STREAM_VECTORS {
        for split in 0..=case.payload.len() {
            for buffer_size in [1_usize, 2, 3, 5, 8] {
                assert_split_decodes(case, split, buffer_size);
            }
        }
    }
}

#[test]
fn stops_reading_at_the_first_eof() {
    // Bytes scripted after the zero-length read must never be requested.
    let mut reader = ScriptedReader::with_buffer_size(
        [
            Step::Bytes(b"done".to_vec()),
            Step::Bytes(Vec::new()),
            Step::Bytes(b"unreachable".to_vec()),
        ],
        2,
    );

    let output = consume_with_buffer(&mut reader, 2).expect("scripted reads must decode");

    assert_eq!(output, "done", "the loop must decode the bytes before EOF");
    assert_eq!(reader.calls, 3, "two short reads and one EOF read");
    assert_eq!(reader.steps.len(), 1, "no read may follow EOF");
}

#[test]
fn propagates_a_read_error_after_partial_output() {
    let mut reader = ScriptedReader::new([
        Step::Bytes(b"partial".to_vec()),
        Step::Fail(io::ErrorKind::PermissionDenied),
        Step::Bytes(b"unreachable".to_vec()),
    ]);

    let result = consume(&mut reader);

    assert!(
        matches!(
            &result,
            Err(PumpError::Io(err)) if err.kind() == io::ErrorKind::PermissionDenied
        ),
        "expected the read error to propagate, got {result:?}"
    );
    assert_eq!(reader.calls, 2, "the loop must stop at the failing read");
}

/// The consumer's own range guard, which `ScriptedReader` cannot exercise.
///
/// `ScriptedReader` refuses an over-long chunk before it returns, so a scripted
/// case would be testing the double's bounds check rather than the consumer's.
/// This drives the loop with a bare closure that claims one byte more than the
/// buffer it was handed: the loop must reject the count it never filled, and
/// must not read again afterwards.
#[test]
fn rejects_a_read_length_beyond_the_buffer() {
    let mut calls = 0;
    let result = consume_with_reader(
        |buffer: &mut [u8]| {
            calls += 1;
            Ok(buffer.len() + 1)
        },
        BufferSize(8),
        "test",
    );

    assert!(
        matches!(result, Err(PumpError::BufferRangeExceeded)),
        "an impossible read length must reach the consumer's guard, got {result:?}"
    );
    assert_eq!(calls, 1, "the loop must not read again after a bad length");
}

#[test]
fn reports_a_refused_scratch_allocation() {
    let result = consume_with_reader(|_buffer| Ok(0), BufferSize(usize::MAX), "test");

    assert!(
        matches!(result, Err(PumpError::BufferAllocationFailed)),
        "an unallocatable scratch buffer must report rather than abort, got {result:?}"
    );
}

#[rstest]
#[case::all_invalid(b"\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF")]
#[case::alternating(b"a\xFFa\xFFa\xFFa\xFF")]
#[case::truncated_leads(b"\xE2\x82\xE2\x82\xE2\x82\xE2\x82")]
#[case::multibyte(b"\xF0\x9F\x8C\xB1\xF0\x9F\x98\x80\xF0\x9F\x8C\xB1\xF0\x9F\x98\x80")]
fn capped_reservations_retry_with_linear_progress(#[case] payload: &[u8]) {
    // Both sizes deliver more output than the allocator's eight-byte minimum
    // capacity, so the four-byte reservation cannot satisfy a read in one
    // call. One-byte reads would fit a single replacement and exercise no
    // retry here; `utf8_tests` drives the decoder directly for that grain.
    for buffer_size in [16_usize, 32] {
        let mut reader =
            ScriptedReader::with_buffer_size([Step::Bytes(payload.to_vec())], buffer_size);

        let (output, retries) = consume_capped(&mut reader, buffer_size, 4)
            .unwrap_or_else(|error| panic!("buffer {buffer_size}: {error}"));

        assert_eq!(
            output,
            String::from_utf8_lossy(payload).into_owned(),
            "buffer {buffer_size}: capped output must match the lossy oracle"
        );
        assert!(
            retries > 0,
            "buffer {buffer_size}: the four-byte cap must force a retry"
        );
        assert!(
            retries <= payload.len().saturating_add(4),
            "buffer {buffer_size}: {retries} retries must stay linear in {} bytes",
            payload.len()
        );
        assert_eq!(
            reader.calls,
            payload.len().div_ceil(buffer_size) + 1,
            "buffer {buffer_size}: read count"
        );
    }
}
