//! Incremental UTF-8 decoding with replacement semantics.
//!
//! `encoding_rs` owns the byte-level state machine: an incomplete trailing
//! sequence is retained between calls, malformed input is replaced with
//! U+FFFD according to the Encoding Standard, and an explicit final call
//! flushes any incomplete tail. This module supplies only Cuprum's stream
//! policies: which constructor to use, how much output capacity to reserve,
//! how allocation failure and non-progress surface, and when the stream ends.
//!
//! The decoder is created with `new_decoder_without_bom_handling`, so a
//! leading UTF-8 BOM is preserved as U+FEFF. Python's `utf-8` codec preserves
//! the BOM; only `utf-8-sig` strips it. `new_decoder` is unsuitable because
//! BOM sniffing can morph the decoder into UTF-16, and
//! `new_decoder_with_bom_removal` would silently drop the BOM.
//!
//! Each call decodes straight from the caller's slice into the output
//! `String`, without copying the input into a temporary buffer. The worst-case
//! output size for the remaining input is reserved fallibly before every call,
//! so a refusal returns [`PumpError::BufferAllocationFailed`] instead of
//! aborting the embedding interpreter. A test-only reservation cap can force
//! `OutputFull` returns; the loop retries with the unconsumed input and fails
//! with [`PumpError::DecoderStalled`] if a retry makes no progress.

use encoding_rs::{CoderResult, UTF_8};

use crate::{PumpError, buffer};

/// Minimum spare output capacity required by `encoding_rs` for UTF-8 output.
///
/// Reserving less can leave the decoder unable to emit one scalar, which is
/// the documented infinite-loop condition rather than an `OutputFull` result.
const MIN_OUTPUT_SPACE: usize = 4;

/// Ceiling on output capacity reserved for one decoder call.
///
/// Production passes [`ReservationCap::UNLIMITED`] and always reserves the
/// full worst case. Tests pass a small cap to force `OutputFull` returns and
/// observe the retry path.
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct ReservationCap(Option<usize>);

impl ReservationCap {
    /// Reserve the decoder's full worst-case output.
    pub(crate) const UNLIMITED: Self = Self(None);

    /// Reserve at most `bytes` beyond the current output length.
    #[cfg(test)]
    pub(crate) const fn limited(bytes: usize) -> Self { Self(Some(bytes)) }

    /// Return the capacity to reserve, never dropping below the API floor.
    fn reserve_amount(self, worst_case: usize) -> usize {
        let requested = worst_case.max(MIN_OUTPUT_SPACE);
        self.0
            .map_or(requested, |cap| requested.min(cap.max(MIN_OUTPUT_SPACE)))
    }
}

/// Stateful UTF-8 replacement decoder for one stream.
pub(crate) struct Utf8ReplacementDecoder {
    decoder: encoding_rs::Decoder,
    reservation: ReservationCap,
    #[cfg(test)]
    retries: usize,
}

impl Utf8ReplacementDecoder {
    /// Create a decoder that preserves a leading BOM and never changes encoding.
    pub(crate) fn new(reservation: ReservationCap) -> Self {
        Self {
            decoder: UTF_8.new_decoder_without_bom_handling(),
            reservation,
            #[cfg(test)]
            retries: 0,
        }
    }

    /// Return how many `OutputFull` retries this decoder has performed.
    #[cfg(test)]
    pub(crate) const fn retries(&self) -> usize { self.retries }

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
            let worst_case = self
                .decoder
                .max_utf8_buffer_length(remaining.len())
                .ok_or(PumpError::LengthOverflow)?;
            output
                .len()
                .checked_add(worst_case)
                .ok_or(PumpError::LengthOverflow)?;
            buffer::reserve_string(output, self.reservation.reserve_amount(worst_case))?;

            let before = output.len();
            let (result, read, _replaced) = self.decoder.decode_to_string(remaining, output, last);
            let unconsumed = remaining
                .get(read..)
                .ok_or(PumpError::BufferRangeExceeded)?;
            let wrote = output.len().saturating_sub(before);
            remaining = unconsumed;

            match classify_decode(&result, read, wrote) {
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
/// no output written the infinite-loop condition. The worst-case reservation
/// prevents it in production, but a test cap or a future policy change must
/// surface as an error rather than spin.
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
    let mut decoder = Utf8ReplacementDecoder::new(ReservationCap::UNLIMITED);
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
