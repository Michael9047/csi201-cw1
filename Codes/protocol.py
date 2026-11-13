"""Length-prefixed UTF-8 JSON messages shared by the client and server."""
import json
import struct

HEADER = struct.Struct("!I")
MAX_PAYLOAD = 131072
VERSION = 1


class ProtocolError(ValueError):
    """The peer sent an invalid frame."""


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant {value}")


def encode(message):
    payload = json.dumps(message, ensure_ascii=True, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    if not 1 <= len(payload) <= MAX_PAYLOAD:
        raise ProtocolError("Invalid payload length")
    return HEADER.pack(len(payload)) + payload


class Decoder:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data):
        self.buffer.extend(data)
        offset = 0
        while len(self.buffer) - offset >= HEADER.size:
            size, = HEADER.unpack_from(self.buffer, offset)
            if not 1 <= size <= MAX_PAYLOAD:
                raise ProtocolError("Invalid payload length")
            start = offset + HEADER.size
            end = start + size
            if len(self.buffer) < end:
                break
            try:
                message = json.loads(self.buffer[start:end].decode("utf-8"),
                                     parse_constant=reject_constant)
            except (ValueError, RecursionError) as exc:
                raise ProtocolError("Invalid UTF-8 or JSON payload") from exc
            if not isinstance(message, dict):
                raise ProtocolError("Expected a JSON object")
            offset = end
            yield message
        del self.buffer[:offset]


def port_number(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError("port must be in 1..65535")
    return port
