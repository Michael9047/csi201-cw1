import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from protocol import LineBuffer, FrameTooLarge, ProtocolError, decode_message, encode_message, MAX_MESSAGE


class ProtocolTests(unittest.TestCase):
    def test_maximum_unicode_quiz_catalogue_fits_one_frame(self):
        # A legal 20-quiz catalogue must not disconnect the submitted client.
        catalogue = {"type": "response", "request_id": "r", "ok": True, "quizzes": [
            {"quiz_id": f"quiz{i}", "title": "😀" * 100, "description": "😀" * 300,
             "question_count": 5} for i in range(20)]}
        encoded = encode_message(catalogue)
        self.assertLessEqual(len(encoded) - 1, MAX_MESSAGE)
        messages = [decode_message(raw) for raw in LineBuffer().feed(encoded)]
        self.assertEqual(messages, [catalogue])

    def test_escaped_lone_surrogates_remain_encodable(self):
        message = {"text": "escaped surrogate: \ud800"}
        self.assertEqual(decode_message(encode_message(message).rstrip(b"\n")), message)

    def test_fragmented_and_coalesced_messages(self):
        encoded = encode_message({"text": "中文 😀"}) + encode_message({"op": "NEXT"})
        frames = LineBuffer()
        result = []
        for chunk in (encoded[:3], encoded[3:9], encoded[9:]):
            result.extend(decode_message(raw) for raw in frames.feed(chunk))
        self.assertEqual(result, [{"text": "中文 😀"}, {"op": "NEXT"}])

    def test_oversized_complete_and_incomplete_frames(self):
        for tail in (b"", b"\n"):
            with self.subTest(tail=tail), self.assertRaises(FrameTooLarge):
                list(LineBuffer().feed(b"x" * (MAX_MESSAGE + 1) + tail))

    def test_oversized_trailing_fragment_after_valid_message(self):
        frames = LineBuffer()
        iterator = frames.feed(b'{}\n' + b'x' * (MAX_MESSAGE + 1))
        self.assertEqual(next(iterator), b'{}')
        with self.assertRaises(FrameTooLarge):
            next(iterator)

    def test_invalid_json_is_recoverable_per_frame(self):
        for raw in (b'[]', b'null', b'\xff', b'{', b'{"n":NaN}', b'[' * 2000):
            with self.subTest(raw=raw[:20]), self.assertRaises(ProtocolError):
                decode_message(raw)


if __name__ == "__main__":
    unittest.main()
