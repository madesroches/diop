"""A synthetic silent WAV stream for Kodi's player: its duration is its data size."""

import math
import struct

import const

# The canonical RIFF/WAVE header of an 8-bit unsigned mono PCM stream.
HEADER_SIZE = 44
CHUNK_SIZE = 64 * 1024
SILENCE_BYTE = b"\x80"
# The largest even data size whose 36 + data_size still fits the header's uint32 chunk size
# (~149 hours at 8000 bytes per second).
MAX_DATA_SIZE = 4294967258

_HEADER = struct.Struct("<4sI4s4sIHHIIHH4sI")


def _silent(message, level="info"):
    pass


class StubError(Exception):
    """Raised when a stub duration or data size cannot be served."""


def wav_header(data_size, sample_rate=const.STUB_SAMPLE_RATE):
    """Return the 44-byte RIFF/WAVE header of an 8-bit unsigned mono PCM stream."""
    if isinstance(data_size, bool) or not isinstance(data_size, int):
        raise StubError("stub data size must be an integer, not %r" % (data_size,))
    if data_size < 0:
        raise StubError("stub data size must not be negative: %d" % data_size)
    if 36 + data_size > 0xFFFFFFFF:
        raise StubError("stub data size %d does not fit the WAV header" % data_size)
    return _HEADER.pack(b"RIFF", 36 + data_size, b"WAVE", b"fmt ", 16, 1, 1, sample_rate,
                        sample_rate, 1, 8, b"data", data_size)


def data_size_for(duration, sample_rate=const.STUB_SAMPLE_RATE, log=None):
    """Return the even data size in bytes of duration seconds of silence, clamped to the cap."""
    log_fn = log or _silent
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        raise StubError("stub duration must be a number of seconds, not %r" % (duration,))
    seconds = float(duration)
    if not math.isfinite(seconds) or seconds <= 0:
        raise StubError("stub duration must be a finite number of seconds > 0, not %r"
                        % (duration,))
    samples = int(round(seconds * sample_rate))
    # RIFF chunks are padded to an even length: one extra sample is 125 us of silence.
    data_size = samples + samples % 2
    if data_size > MAX_DATA_SIZE:
        data_size = MAX_DATA_SIZE
        log_fn("diop: the stub duration %.1fs is longer than the WAV header can describe; "
               "serving the %.1f-hour maximum instead"
               % (seconds, MAX_DATA_SIZE / float(sample_rate) / 3600.0), "warning")
    return data_size


class SilenceStub:
    """A synthetic silent WAV of duration seconds: size, content_type, name, iter_range."""

    content_type = const.STUB_CONTENT_TYPE
    name = const.STUB_NAME

    def __init__(self, duration, sample_rate=const.STUB_SAMPLE_RATE, log=None):
        self.data_size = data_size_for(duration, sample_rate, log)
        self.size = HEADER_SIZE + self.data_size
        self._header = wav_header(self.data_size, sample_rate)

    def iter_range(self, start, length):
        """Yield the bytes of the stub from start for length bytes, at most CHUNK_SIZE at a time."""
        position = start
        end = min(start + length, self.size)
        while position < end:
            stop = min(end, position + CHUNK_SIZE)
            if position < HEADER_SIZE:
                chunk = self._header[position:min(stop, HEADER_SIZE)]
                fill = stop - max(position, HEADER_SIZE)
                if fill > 0:
                    chunk += SILENCE_BYTE * fill
            else:
                chunk = SILENCE_BYTE * (stop - position)
            if not chunk:
                break
            yield chunk
            position = stop
