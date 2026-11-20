"""Bounded UTF-8 JSON-line framing shared by the submitted client and server."""
import json

MAX_MESSAGE = 64 * 1024


class ProtocolError(ValueError):
    """One complete frame could be recovered, but its payload is invalid."""


class FrameTooLarge(ProtocolError):
    """Close the connection: continuing to buffer would exceed the frame limit."""


def encode_message(message):
    # Keep valid Unicode in UTF-8: ASCII escaping can triple the size of a legal
    # emoji-rich catalogue. Escape only lone surrogate code points if present.
    return (json.dumps(message, ensure_ascii=False, allow_nan=False) + "\n").encode(
        "utf-8", errors="backslashreplace")


def decode_message(raw):
    def invalid_constant(value):
        raise ValueError(f"Non-JSON number: {value}")
    try:
        message = json.loads(raw.decode("utf-8"), parse_constant=invalid_constant)
        if not isinstance(message, dict):
            raise ValueError("Message must be a JSON object")
        return message
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ProtocolError("Expected one UTF-8 JSON object") from exc


class LineBuffer:
    def __init__(self):
        self.buffer = b""

    def feed(self, chunk):
        self.buffer += chunk
        while b"\n" in self.buffer:
            raw, self.buffer = self.buffer.split(b"\n", 1)
            if len(raw) > MAX_MESSAGE:
                raise FrameTooLarge("Message exceeds 65536 bytes")
            if raw:
                yield raw
        if len(self.buffer) > MAX_MESSAGE:
            raise FrameTooLarge("Message exceeds 65536 bytes")
