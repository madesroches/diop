import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import proto
from proto import ProtoError


class VarintTest(unittest.TestCase):
    def test_round_trip_around_boundaries(self):
        for value in (0, 1, 127, 128, 129, 16383, 16384, 16385, 2 ** 32, 2 ** 63 - 1):
            with self.subTest(value=value):
                encoded = proto.encode_varint(value)
                decoded, pos = proto.decode_varint(encoded)
                self.assertEqual(decoded, value)
                self.assertEqual(pos, len(encoded))

    def test_byte_lengths(self):
        self.assertEqual(len(proto.encode_varint(127)), 1)
        self.assertEqual(len(proto.encode_varint(128)), 2)
        self.assertEqual(len(proto.encode_varint(16383)), 2)
        self.assertEqual(len(proto.encode_varint(16384)), 3)

    def test_truncated_varint_raises(self):
        with self.assertRaises(ProtoError):
            proto.decode_varint(b"\x80")
        with self.assertRaises(ProtoError):
            proto.decode_varint(b"\x80\x80")

    def test_negative_varint_raises(self):
        with self.assertRaises(ProtoError):
            proto.encode_varint(-1)


class EncodeDecodeTest(unittest.TestCase):
    PAYLOAD = {"type": "LOAD", "media": {"contentId": "http://192.168.2.10:1234/abc/movie.mp4"}}

    def test_full_envelope_round_trip(self):
        text = json.dumps(self.PAYLOAD)
        body = proto.encode("sender-0", "receiver-0", "urn:x-cast:com.google.cast.receiver", text)
        fields = proto.decode(body)
        self.assertEqual(fields[proto.FIELD_PROTOCOL_VERSION], 0)
        self.assertEqual(fields[proto.FIELD_SOURCE_ID], b"sender-0")
        self.assertEqual(fields[proto.FIELD_DESTINATION_ID], b"receiver-0")
        self.assertEqual(fields[proto.FIELD_NAMESPACE], b"urn:x-cast:com.google.cast.receiver")
        self.assertEqual(fields[proto.FIELD_PAYLOAD_TYPE], 0)
        self.assertEqual(fields[proto.FIELD_PAYLOAD_UTF8], text)
        self.assertEqual(json.loads(fields[proto.FIELD_PAYLOAD_UTF8]), self.PAYLOAD)

    def test_minimal_envelope_omits_two_fields(self):
        body = proto.encode("sender-0", "receiver-0", "urn:x-cast:com.google.cast.tp.heartbeat",
                            '{"type": "PING"}', envelope="minimal")
        fields = proto.decode(body)
        self.assertNotIn(proto.FIELD_PROTOCOL_VERSION, fields)
        self.assertNotIn(proto.FIELD_PAYLOAD_TYPE, fields)
        self.assertEqual(fields[proto.FIELD_PAYLOAD_UTF8], '{"type": "PING"}')

    def test_multi_byte_payload(self):
        text = json.dumps({"type": "MEDIA_STATUS", "status": [{"title": "x" * 300}]})
        body = proto.encode("sender-0", "receiver-0", "urn:x-cast:com.google.cast.media", text)
        self.assertEqual(proto.decode(body)[proto.FIELD_PAYLOAD_UTF8], text)

    def test_unknown_fields_are_skipped(self):
        known = proto.encode("sender-0", "receiver-0", "urn:x-cast:com.google.cast.media", '{"type": "PONG"}')
        unknown_varint = proto.encode_varint((9 << 3) | 0) + proto.encode_varint(7)
        unknown_bytes = proto.encode_varint((10 << 3) | 2) + proto.encode_varint(3) + b"abc"
        fields = proto.decode(unknown_varint + known + unknown_bytes)
        self.assertEqual(sorted(fields), sorted(proto.KNOWN_FIELDS))
        self.assertEqual(fields[proto.FIELD_PAYLOAD_UTF8], '{"type": "PONG"}')

    def test_truncated_length_delimited_field_raises(self):
        body = proto.encode("sender-0", "receiver-0", "urn:x-cast:com.google.cast.media", '{"type": "PONG"}')
        with self.assertRaises(ProtoError):
            proto.decode(body[:-3])

    def test_truncated_varint_raises(self):
        with self.assertRaises(ProtoError):
            proto.decode(proto.encode_varint((2 << 3) | 0) + b"\x80")

    def test_bad_wire_type_raises(self):
        for wire_type in (1, 3, 4, 5):
            with self.subTest(wire_type=wire_type):
                tag = proto.encode_varint((7 << 3) | wire_type)
                with self.assertRaises(ProtoError):
                    proto.decode(tag + b"\x00\x00\x00\x00\x00\x00\x00\x00")

    def test_unknown_envelope_raises(self):
        with self.assertRaises(ProtoError):
            proto.encode("sender-0", "receiver-0", "ns", "{}", envelope="tiny")


if __name__ == "__main__":
    unittest.main()
