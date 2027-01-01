import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import stub
from stub import HEADER_SIZE, MAX_DATA_SIZE, SILENCE_BYTE, SilenceStub, StubError, data_size_for, wav_header


def header_fields(header):
    """Unpack the 44-byte header into its named fields."""
    return struct.unpack("<4sI4s4sIHHIIHH4sI", header)


class WavHeaderTest(unittest.TestCase):
    def test_every_field_of_a_known_data_size(self):
        header = wav_header(8000)
        self.assertEqual(len(header), HEADER_SIZE)
        self.assertEqual(header_fields(header), (b"RIFF", 8036, b"WAVE", b"fmt ", 16, 1, 1, 8000,
                                                8000, 1, 8, b"data", 8000))

    def test_the_offsets_of_the_fixed_fields(self):
        header = wav_header(0)
        self.assertEqual(header[0:4], b"RIFF")
        self.assertEqual(struct.unpack("<I", header[4:8])[0], 36)
        self.assertEqual(header[8:12], b"WAVE")
        self.assertEqual(header[12:16], b"fmt ")
        self.assertEqual(struct.unpack("<I", header[16:20])[0], 16)
        self.assertEqual(struct.unpack("<H", header[20:22])[0], 1)
        self.assertEqual(struct.unpack("<H", header[22:24])[0], 1)
        self.assertEqual(struct.unpack("<I", header[24:28])[0], 8000)
        self.assertEqual(struct.unpack("<I", header[28:32])[0], 8000)
        self.assertEqual(struct.unpack("<H", header[32:34])[0], 1)
        self.assertEqual(struct.unpack("<H", header[34:36])[0], 8)
        self.assertEqual(header[36:40], b"data")
        self.assertEqual(struct.unpack("<I", header[40:44])[0], 0)

    def test_a_custom_sample_rate_sets_the_byte_rate_to_the_same_number(self):
        # 8-bit mono: byte_rate is the sample rate and block_align is 1.
        fields = header_fields(wav_header(4000, sample_rate=4000))
        self.assertEqual(fields[7], 4000)
        self.assertEqual(fields[8], 4000)
        self.assertEqual(fields[9], 1)

    def test_the_largest_accepted_size_is_the_even_cap(self):
        header = wav_header(MAX_DATA_SIZE)
        self.assertEqual(MAX_DATA_SIZE % 2, 0)
        self.assertEqual(struct.unpack("<I", header[4:8])[0], 36 + MAX_DATA_SIZE)
        # 36 + the next even size no longer fits a uint32.
        self.assertGreater(36 + MAX_DATA_SIZE + 2, 0xFFFFFFFF)
        self.assertEqual(struct.unpack("<I", header[40:44])[0], MAX_DATA_SIZE)

    def test_a_size_that_does_not_fit_a_uint32_raises(self):
        with self.assertRaises(StubError) as context:
            wav_header(MAX_DATA_SIZE + 2)
        self.assertIn("does not fit the WAV header", str(context.exception))


class DataSizeForTest(unittest.TestCase):
    def test_one_second_is_eight_thousand_bytes(self):
        self.assertEqual(data_size_for(1.0), 8000)
        self.assertEqual(data_size_for(60), 480000)
        self.assertEqual(data_size_for(2.5), 20000)

    def test_samples_are_rounded_up_to_an_even_count(self):
        # 0.000375 s is three samples at 8000 Hz: one more sample (125 us) pads the chunk.
        self.assertEqual(data_size_for(3 / 8000.0), 4)
        # 0.0001 s rounds to one sample, also padded to two.
        self.assertEqual(data_size_for(0.0001), 2)
        # An already even sample count is untouched.
        self.assertEqual(data_size_for(2 / 8000.0), 2)

    def test_the_even_round_up_happens_before_the_clamp(self):
        original = stub.MAX_DATA_SIZE
        stub.MAX_DATA_SIZE = 41  # an odd cap, so rounding first is visible
        self.addCleanup(setattr, stub, "MAX_DATA_SIZE", original)
        self.assertEqual(data_size_for(30 / 8000.0), 30)
        self.assertEqual(data_size_for(41 / 8000.0), 41)
        self.assertEqual(data_size_for(41 / 8000.0, log=lambda message, level="info": None), 41)

    def test_a_huge_duration_is_clamped_to_the_cap_and_still_has_a_header(self):
        self.assertEqual(data_size_for(1e9), MAX_DATA_SIZE)
        self.assertEqual(data_size_for(MAX_DATA_SIZE / 8000.0), MAX_DATA_SIZE)
        self.assertEqual(len(wav_header(data_size_for(1e9))), HEADER_SIZE)

    def test_a_bad_duration_raises(self):
        cases = (("zero", 0), ("a float zero", 0.0), ("negative", -1), ("a negative float", -0.5),
                 ("nan", float("nan")), ("infinite", float("inf")),
                 ("negative infinite", float("-inf")), ("a string", "60"),
                 ("none", None), ("a boolean", True), ("a list", [60]))
        for label, duration in cases:
            with self.subTest(case=label):
                with self.assertRaises(StubError):
                    data_size_for(duration)

    def test_the_clamp_is_logged_at_warning_through_the_given_log(self):
        logs = []
        self.assertEqual(data_size_for(1e9, log=lambda message, level="info": logs.append((message, level))),
                         MAX_DATA_SIZE)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0][1], "warning")
        self.assertIn("max", logs[0][0])
        self.assertIn("diop: ", logs[0][0])

    def test_no_logger_means_the_clamp_is_silent(self):
        self.assertEqual(data_size_for(1e9), MAX_DATA_SIZE)
        self.assertEqual(data_size_for(1e9, log=None), MAX_DATA_SIZE)

    def test_a_duration_inside_the_cap_logs_nothing(self):
        logs = []
        data_size_for(60, log=lambda message, level="info": logs.append(message))
        self.assertEqual(logs, [])


class SilenceStubTest(unittest.TestCase):
    def test_size_content_type_name_and_data_size(self):
        silence = SilenceStub(1.0)
        self.assertEqual(silence.data_size, 8000)
        self.assertEqual(silence.size, HEADER_SIZE + 8000)
        self.assertEqual(silence.content_type, "audio/wav")
        self.assertEqual(silence.name, "stub.wav")
        self.assertEqual(silence.content_type, const.STUB_CONTENT_TYPE)

    def test_a_bad_duration_raises_stub_error(self):
        for duration in (0, -5, float("inf"), "60", None):
            with self.subTest(duration=duration):
                with self.assertRaises(StubError):
                    SilenceStub(duration)

    def test_a_huge_duration_keeps_the_given_logger(self):
        logs = []
        silence = SilenceStub(1e9, log=lambda message, level="info": logs.append((message, level)))
        self.assertEqual(silence.data_size, MAX_DATA_SIZE)
        self.assertEqual([level for _, level in logs], ["warning"])

    def test_the_full_header_range_is_the_header(self):
        silence = SilenceStub(1.0)
        chunks = list(silence.iter_range(0, HEADER_SIZE))
        self.assertEqual(b"".join(chunks), wav_header(silence.data_size))

    def test_a_range_inside_the_data_is_fill(self):
        silence = SilenceStub(1.0)
        chunks = list(silence.iter_range(HEADER_SIZE, 10))
        self.assertEqual(chunks, [SILENCE_BYTE * 10])
        self.assertEqual(b"".join(list(silence.iter_range(HEADER_SIZE, 1))), b"\x80")

    def test_a_range_spanning_the_header_boundary_is_header_then_fill(self):
        silence = SilenceStub(1.0)
        body = b"".join(silence.iter_range(40, 10))
        self.assertEqual(body[:4], wav_header(silence.data_size)[40:44])
        self.assertEqual(body[4:], SILENCE_BYTE * 6)

    def test_a_range_past_the_end_stops_at_the_size(self):
        silence = SilenceStub(1.0)
        body = b"".join(silence.iter_range(silence.size - 4, 100))
        self.assertEqual(body, SILENCE_BYTE * 4)
        self.assertEqual(list(silence.iter_range(silence.size, 10)), [])
        self.assertEqual(list(silence.iter_range(silence.size + 100, 10)), [])

    def test_a_range_longer_than_the_stub_is_clamped(self):
        silence = SilenceStub(1.0)
        body = b"".join(silence.iter_range(0, silence.size * 2))
        self.assertEqual(len(body), silence.size)

    def test_chunks_never_exceed_the_chunk_size(self):
        silence = SilenceStub(60.0)
        chunks = list(silence.iter_range(0, silence.size))
        self.assertGreater(len(chunks), 1)
        self.assertLessEqual(max(len(chunk) for chunk in chunks), stub.CHUNK_SIZE)

    def test_every_chunk_concatenated_is_the_header_and_the_fill(self):
        silence = SilenceStub(2.0)
        self.assertEqual(silence.size, 44 + 16000)
        self.assertEqual(b"".join(silence.iter_range(0, silence.size)),
                         wav_header(16000) + SILENCE_BYTE * 16000)
        self.assertEqual(b"".join(silence.iter_range(0, silence.size)),
                         b"".join(silence.iter_range(0, silence.size)))

    def test_a_slice_of_the_whole_stub_matches_the_same_bytes(self):
        silence = SilenceStub(1.0)
        whole = b"".join(silence.iter_range(0, silence.size))
        for start, length in ((0, 1), (43, 3), (100, 500), (7990, 100)):
            with self.subTest(start=start, length=length):
                self.assertEqual(b"".join(silence.iter_range(start, length)),
                                 whole[start:start + length])


if __name__ == "__main__":
    unittest.main()
