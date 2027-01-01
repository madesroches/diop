"""The CastMessage protobuf envelope: just enough protobuf wire format, stdlib only."""

FIELD_PROTOCOL_VERSION = 1
FIELD_SOURCE_ID = 2
FIELD_DESTINATION_ID = 3
FIELD_NAMESPACE = 4
FIELD_PAYLOAD_TYPE = 5
FIELD_PAYLOAD_UTF8 = 6

KNOWN_FIELDS = (
    FIELD_PROTOCOL_VERSION,
    FIELD_SOURCE_ID,
    FIELD_DESTINATION_ID,
    FIELD_NAMESPACE,
    FIELD_PAYLOAD_TYPE,
    FIELD_PAYLOAD_UTF8,
)

WIRE_VARINT = 0
WIRE_LENGTH = 2

ENVELOPES = ("full", "minimal")


class ProtoError(Exception):
    """Raised when a CastMessage frame cannot be encoded or decoded."""


def encode_varint(value):
    """Encode a non-negative integer as a protobuf varint."""
    if value < 0:
        raise ProtoError("varint cannot be negative: %d" % value)
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def decode_varint(buf, pos=0):
    """Decode a protobuf varint at pos; return (value, next_pos)."""
    result = 0
    shift = 0
    length = len(buf)
    while True:
        if pos >= length:
            raise ProtoError("truncated varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ProtoError("varint is longer than ten bytes")


def _varint_field(number, value):
    return encode_varint((number << 3) | WIRE_VARINT) + encode_varint(value)


def _bytes_field(number, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return encode_varint((number << 3) | WIRE_LENGTH) + encode_varint(len(data)) + data


def encode(source_id, destination_id, namespace, payload_utf8, envelope="full"):
    """Encode a CastMessage. envelope="minimal" omits protocol_version and payload_type."""
    if envelope not in ENVELOPES:
        raise ProtoError("unknown envelope: %r" % (envelope,))
    out = bytearray()
    if envelope == "full":
        out += _varint_field(FIELD_PROTOCOL_VERSION, 0)
    out += _bytes_field(FIELD_SOURCE_ID, source_id)
    out += _bytes_field(FIELD_DESTINATION_ID, destination_id)
    out += _bytes_field(FIELD_NAMESPACE, namespace)
    if envelope == "full":
        out += _varint_field(FIELD_PAYLOAD_TYPE, 0)
    out += _bytes_field(FIELD_PAYLOAD_UTF8, payload_utf8)
    return bytes(out)


def decode(frame):
    """Decode a CastMessage body into a dict keyed by field number.

    Wire types 0 (varint) and 2 (length-delimited) are handled; payload_utf8 is returned as
    str, unknown field numbers are skipped, anything else raises ProtoError.
    """
    if isinstance(frame, (bytearray, memoryview)):
        frame = bytes(frame)
    fields = {}
    pos = 0
    end = len(frame)
    while pos < end:
        tag, pos = decode_varint(frame, pos)
        number = tag >> 3
        wire_type = tag & 0x07
        if number == 0:
            raise ProtoError("invalid field number 0")
        if wire_type == WIRE_VARINT:
            value, pos = decode_varint(frame, pos)
        elif wire_type == WIRE_LENGTH:
            size, pos = decode_varint(frame, pos)
            if pos + size > end:
                raise ProtoError("truncated length-delimited field %d" % number)
            value = frame[pos:pos + size]
            pos += size
            if number == FIELD_PAYLOAD_UTF8:
                try:
                    value = value.decode("utf-8")
                except UnicodeDecodeError as error:
                    raise ProtoError("payload_utf8 is not valid UTF-8: %s" % error)
        else:
            raise ProtoError("unsupported wire type %d on field %d" % (wire_type, number))
        if number in KNOWN_FIELDS:
            fields[number] = value
    return fields
