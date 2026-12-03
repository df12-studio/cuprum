//! Incremental UTF-8 decoding with replacement semantics.
//!
//! `encoding_rs` owns the byte-level state machine: an incomplete trailing
//! sequence is retained between calls, malformed input is replaced with
//! U+FFFD according to the Encoding Standard, and an explicit final call
//! flushes any incomplete tail. This module supplies only Cuprum's stream
//! policies: which constructor to use, how large an output slice to expose,
//! how allocation failure and non-progress surface, and when the stream ends.
//!
//! The decoder is created with `new_decoder_without_bom_handling`, so a
//! leading UTF-8 BOM is preserved as U+FEFF. Python's `utf-8` codec preserves
//! the BOM; only `utf-8-sig` strips it. `new_decoder` is unsuitable because
//! BOM sniffing can morph the decoder into UTF-16, and
//! `new_decoder_with_bom_removal` would silently drop the BOM.
//!
//! Each call decodes from the caller's slice into a bounded, reusable output
//! scratch slice, then appends only the produced UTF-8 to the output `String`
//! after a fallible reservation. `decode_to_string` would instead expose all
//! spare `String` capacity, and `encoding_rs` walks every page of that spare
//! capacity on each call; geometric growth plus short reads would make that
//! walk quadratic. Sizing the scratch from `max_utf8_buffer_length` bounds the
//! page work while keeping the output append fallible. A test-only
//! reservation cap can force `OutputFull` returns; the loop retries with the
//! unconsumed input and fails with [`PumpError::DecoderStalled`] if a retry
//! makes no progress.

use encoding_rs::{CoderResult, UTF_8};

use crate::{PumpError, buffer};

/// Minimum output space required by `encoding_rs` for UTF-8 output.
///
/// Reserving less can leave the decoder unable to emit one scalar, which is
/// the documented infinite-loop condition rather than an `OutputFull` result.
const MIN_OUTPUT_SPACE: usize = 4;

/// Size of the reusable output scratch slice.
///
/// This is large enough to make normal reads one or two decoder calls and
/// small enough that the per-call page initialization stays bounded even when
/// the caller reads a gibibyte at once. Miri uses a smaller slice so the many
/// short decodes in the split matrices do not spend the run allocating and
/// interpreting large scratch buffers; it bounds runtime without weakening
/// interpretation.
#[cfg(not(miri))]
const OUTPUT_SCRATCH_BYTES: usize = 64 * 1024;

/// Size of the reusable output scratch slice under Miri.
#[cfg(miri)]
const OUTPUT_SCRATCH_BYTES: usize = 1024;

/// Ceiling on the output scratch slice for one decoder call.
///
/// Production passes [`ReservationCap::UNLIMITED`] and exposes the full
/// bounded scratch. Tests pass a small cap to force `OutputFull` returns and
/// observe the retry path.
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct ReservationCap(Option<usize>);

impl ReservationCap {
    /// Expose the decoder's full bounded scratch.
    pub(crate) const UNLIMITED: Self = Self(None);

    /// Expose at most `bytes` of output space.
    #[cfg(test)]
    pub(crate) const fn limited(bytes: usize) -> Self { Self(Some(bytes)) }

    /// Return the slice length to expose, never dropping below the API floor.
    fn reserve_amount(self, worst_case: usize) -> usize {
        let requested = worst_case.max(MIN_OUTPUT_SPACE);
        self.0
            .map_or(requested, |cap| requested.min(cap.max(MIN_OUTPUT_SPACE)))
    }
}

/// Test-only control over the next decoder call.
#[cfg(all(test, unix))]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum ForcedDecode {
    /// Use the real `encoding_rs` result.
    #[default]
    Normal,
    /// Return `OutputFull` with no input read and no output written.
    Stall,
}

/// Stateful UTF-8 replacement decoder for one stream.
pub(crate) struct Utf8ReplacementDecoder {
    decoder: encoding_rs::Decoder,
    reservation: ReservationCap,
    scratch: Vec<u8>,
    #[cfg(test)]
    retries: usize,
    #[cfg(all(test, unix))]
    forced: ForcedDecode,
}

impl Utf8ReplacementDecoder {
    /// Create a decoder that preserves a leading BOM and never changes encoding.
    ///
    /// # Errors
    /// Returns [`PumpError::BufferAllocationFailed`] when the reusable output
    /// scratch slice cannot be allocated.
    pub(crate) fn new(reservation: ReservationCap) -> Result<Self, PumpError> {
        let mut scratch = Vec::new();
        buffer::reserve_bytes(&mut scratch, OUTPUT_SCRATCH_BYTES)?;
        scratch.resize(OUTPUT_SCRATCH_BYTES, 0_u8);
        Ok(Self {
            decoder: UTF_8.new_decoder_without_bom_handling(),
            reservation,
            scratch,
            #[cfg(test)]
            retries: 0,
            #[cfg(all(test, unix))]
            forced: ForcedDecode::Normal,
        })
    }

    /// Create a test decoder with an output-slice cap.
    #[cfg(test)]
    pub(crate) fn with_reservation_cap(cap: usize) -> Result<Self, PumpError> {
        Self::new(ReservationCap::limited(cap))
    }

    /// Return how many `OutputFull` retries this decoder has performed.
    #[cfg(test)]
    pub(crate) const fn retries(&self) -> usize { self.retries }

    /// Make the next decode call report `OutputFull` without progress.
    #[cfg(all(test, unix))]
    pub(crate) const fn force_stall_once(&mut self) { self.forced = ForcedDecode::Stall; }

    /// Decode one non-final chunk, appending complete text to `output`.
    ///
    /// # Errors
    /// Returns a length, allocation, or progress failure.
    pub(crate) fn decode(&mut self, input: &[u8], output: &mut String) -> Result<(), PumpError> {
        self.decode_with(input, output, false)
    }

    /// Finalize the stream, appending a replacement for an incomplete tail.
    ///
    /// Consuming the decoder makes a second finalization impossible: the
    /// `encoding_rs` contract forbids using a finished decoder.
    ///
    /// # Errors
    /// Returns a length, allocation, or progress failure.
    pub(crate) fn finish(mut self, output: &mut String) -> Result<(), PumpError> {
        self.decode_with(&[], output, true)
    }

    /// Decode `input` until every byte is consumed or the output is full.
    fn decode_with(
        &mut self,
        input: &[u8],
        output: &mut String,
        last: bool,
    ) -> Result<(), PumpError> {
        let mut remaining = input;
        loop {
            #[cfg(all(test, unix))]
            let forced = std::mem::replace(&mut self.forced, ForcedDecode::Normal);
            let worst_case = self
                .decoder
                .max_utf8_buffer_length(remaining.len())
                .ok_or(PumpError::LengthOverflow)?;
            let scratch_len = self
                .reservation
                .reserve_amount(worst_case)
                .min(self.scratch.len());
            let scratch = self
                .scratch
                .get_mut(..scratch_len)
                .ok_or(PumpError::BufferRangeExceeded)?;
            #[cfg(all(test, unix))]
            let (result, read, written) = if forced == ForcedDecode::Stall {
                (CoderResult::OutputFull, 0, 0)
            } else {
                let (result, read, written, _replaced) =
                    self.decoder.decode_to_utf8(remaining, scratch, last);
                (result, read, written)
            };
            #[cfg(not(all(test, unix)))]
            let (result, read, written, _replaced) =
                self.decoder.decode_to_utf8(remaining, scratch, last);
            let unconsumed = remaining
                .get(read..)
                .ok_or(PumpError::BufferRangeExceeded)?;
            let produced = scratch
                .get(..written)
                .ok_or(PumpError::BufferRangeExceeded)?;
            // encoding_rs guarantees its output is valid UTF-8. Treating a
            // violation as a decoder stall keeps the failure typed instead of
            // panicking in the safe crate.
            let text = std::str::from_utf8(produced).map_err(|_| PumpError::DecoderStalled)?;
            output
                .len()
                .checked_add(text.len())
                .ok_or(PumpError::LengthOverflow)?;
            buffer::reserve_string(output, text.len())?;
            output.push_str(text);
            remaining = unconsumed;

            match classify_decode(&result, read, written) {
                Ok(DecodeStep::Finished) => return Ok(()),
                Ok(DecodeStep::Retried) => {
                    #[cfg(test)]
                    self.record_retry();
                }
                Err(error) => {
                    report_stall(remaining.len(), output.len(), last);
                    return Err(error);
                }
            }
        }
    }

    /// Record one output-full retry for the test-only counter.
    #[cfg(test)]
    const fn record_retry(&mut self) { self.retries = self.retries.saturating_add(1); }
}

/// What the decode loop must do after one `encoding_rs` call.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum DecodeStep {
    /// Every input byte was consumed.
    Finished,
    /// The output filled; retry with the unconsumed input.
    Retried,
}

/// Classify one decoder result, rejecting a retry that made no progress.
///
/// The `encoding_rs` documentation calls `OutputFull` with no input read and
/// no output written the infinite-loop condition. The bounded scratch is
/// sized from the worst case, so production does not reach it, but a test cap
/// or a future policy change must surface as an error rather than spin.
const fn classify_decode(
    result: &CoderResult,
    read: usize,
    wrote: usize,
) -> Result<DecodeStep, PumpError> {
    match result {
        CoderResult::InputEmpty => Ok(DecodeStep::Finished),
        CoderResult::OutputFull if read == 0 && wrote == 0 => Err(PumpError::DecoderStalled),
        CoderResult::OutputFull => Ok(DecodeStep::Retried),
    }
}

/// Report a decoder stall with bounded sizes and no payload bytes.
pub(crate) fn report_stall(input_bytes: usize, output_bytes: usize, last: bool) {
    tracing::error!(
        error_category = "decoder_stalled",
        input_bytes,
        output_bytes,
        last,
        "UTF-8 decoder made no progress"
    );
}

/// Decode `chunks` through one incremental decoder.
///
/// With `final_chunk`, the helper finalizes exactly once; without it, the
/// decoder is dropped with any incomplete tail unflushed. A second
/// finalization is impossible because finalization consumes the decoder.
#[cfg(test)]
pub(crate) fn decode_chunks(chunks: &[&[u8]], final_chunk: bool) -> Result<String, PumpError> {
    let mut decoder = Utf8ReplacementDecoder::new(ReservationCap::UNLIMITED)?;
    let mut output = String::new();
    for chunk in chunks {
        decoder.decode(chunk, &mut output)?;
    }
    if final_chunk {
        decoder.finish(&mut output)?;
    }
    Ok(output)
}

#[cfg(test)]
#[path = "utf8_tests.rs"]
mod tests;
