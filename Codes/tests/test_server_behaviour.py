"""Server regressions; local runs are not official Docker assessment evidence."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import QuizServer


class CaptureClient:
    def __init__(self, uid="alice"):
        self.user_id = uid
        self.name = uid.title()
        self.room_id = None
        self.messages = []
        self.alive = True

    def send(self, message):
        self.messages.append(message)


class ServerBehaviourTests(unittest.TestCase):
    def setUp(self):
        self.server = QuizServer("127.0.0.1", 5000,
                                 Path(__file__).resolve().parents[1] / "questions.json")
        self.client = CaptureClient()

    def request(self, op, **fields):
        self.server.handle(self.client, {"request_id": "test", "op": op, **fields})
        return self.client.messages[-1]

    def playing_room(self):
        self.request("CREATE_ROOM", quiz_id="network-basics")
        room = self.server.rooms[self.client.room_id]
        room.update(status="playing", question_index=1, deadline=time.monotonic() + 10)
        return room

    def test_wrong_room_type_returns_error(self):
        for value in (None, 42, [], {}):
            with self.subTest(value=value):
                self.assertFalse(self.request("JOIN_ROOM", room_id=value)["ok"])

    def test_wrong_quiz_type_returns_error(self):
        for value in (None, 42, [], {}):
            with self.subTest(value=value):
                self.assertFalse(self.request("CREATE_ROOM", quiz_id=value)["ok"])

    def test_boolean_request_id_is_rejected(self):
        self.server.handle(self.client, {"request_id": True, "op": "LIST_QUIZZES"})
        self.assertFalse(self.client.messages[-1]["ok"])

    def test_stale_question_answer_cannot_score_next_question(self):
        room = self.playing_room()
        result = self.request("ANSWER", room_id=room["room_id"],
                              question_id="NET001", answer="A")
        self.assertFalse(result["ok"])
        self.assertEqual(room["answers"], {})

    def test_wrong_room_answer_is_rejected(self):
        room = self.playing_room()
        self.assertFalse(self.request("ANSWER", room_id="OTHER1",
                                      question_id="NET002", answer="A")["ok"])
        self.assertEqual(room["answers"], {})

    def test_missing_question_id_is_rejected(self):
        room = self.playing_room()
        self.assertFalse(self.request("ANSWER", room_id=room["room_id"], answer="A")["ok"])

    def test_current_answer_accepted_once(self):
        room = self.playing_room()
        fields = dict(room_id=room["room_id"], question_id="NET002", answer="A")
        self.assertTrue(self.request("ANSWER", **fields)["ok"])
        self.assertFalse(self.request("ANSWER", **fields)["ok"])
        self.assertEqual(room["answers"], {"alice": "A"})

    def test_late_answer_is_rejected(self):
        room = self.playing_room()
        room["deadline"] = time.monotonic() - 1
        self.assertFalse(self.request("ANSWER", room_id=room["room_id"],
                                      question_id="NET002", answer="A")["ok"])

    def test_catalogue_does_not_disclose_questions(self):
        listing = self.request("LIST_QUIZZES")
        self.assertEqual(len(listing["quizzes"]), 2)
        for quiz in listing["quizzes"]:
            self.assertEqual(set(quiz), {"quiz_id", "title", "description", "question_count"})


if __name__ == "__main__":
    unittest.main()
