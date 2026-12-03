"""Room lifetime regressions, including deterministic reuse of a deleted ID."""
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import QuizServer
from test_server_behaviour import CaptureClient


class RoomLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.server = QuizServer("127.0.0.1", 5000,
                                 Path(__file__).resolve().parents[1] / "questions.json")
        self.host, self.peer = CaptureClient("host"), CaptureClient("peer")
        self.command(self.host, "CREATE_ROOM", quiz_id="network-basics")
        self.room_id = self.host.room_id
        self.room = self.server.rooms[self.room_id]
        self.command(self.peer, "JOIN_ROOM", room_id=self.room_id)
        self.addCleanup(self.server.shutdown)

    def command(self, client, op, **fields):
        self.server.handle(client, {"request_id": "test", "op": op, **fields})
        response = next(m for m in reversed(client.messages) if m.get("type") == "response")
        self.assertTrue(response["ok"], response)
        return response

    def schedule_game(self):
        self.command(self.host, "READY")
        self.command(self.peer, "READY")
        with patch.object(self.server, "start_worker") as start:
            self.command(self.host, "START")
        return start.call_args.args

    def start_game_thread(self):
        target, *args = self.schedule_game()
        worker = threading.Thread(target=target, args=args, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 1)
        return worker

    def wait_for_question(self):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if any(m.get("event") == "question" for m in self.peer.messages):
                return
            time.sleep(.005)
        self.fail("Game worker did not publish a question")

    def reuse_id(self):
        replacement = CaptureClient("replacement")
        fake_uuid = SimpleNamespace(hex=self.room_id.lower() + "0" * 26)
        with patch("server.uuid", SimpleNamespace(uuid4=lambda: fake_uuid)):
            self.command(replacement, "CREATE_ROOM", quiz_id="python-basics")
        self.assertEqual(replacement.room_id, self.room_id)
        return replacement

    def test_room_survives_with_one_member_in_every_state(self):
        for state in ("waiting", "playing", "finished"):
            with self.subTest(state=state):
                self.room["status"] = state
                self.command(self.host, "LEAVE")
                self.assertIs(self.server.rooms[self.room_id], self.room)
                self.assertEqual(list(self.room["players"]), ["peer"])
                self.assertEqual(self.room["host"], "peer")
                self.assertFalse(self.room["closed"])
                # Restore waiting membership to check the next state independently.
                self.room["status"] = "waiting"
                self.command(self.host, "JOIN_ROOM", room_id=self.room_id)
        self.command(self.host, "LEAVE")
        self.command(self.peer, "LEAVE")
        self.assertNotIn(self.room_id, self.server.rooms)
        self.assertTrue(self.room["closed"])

    def test_empty_room_wakes_its_worker_without_waiting_for_deadline(self):
        worker = self.start_game_thread()
        self.wait_for_question()
        self.command(self.host, "LEAVE")
        self.command(self.peer, "LEAVE")
        worker.join(1)
        self.assertFalse(worker.is_alive(), "Empty room worker waited for the 30-second deadline")
        self.assertFalse(any(m.get("event") == "question_result" for m in self.peer.messages))

    def test_delayed_worker_cannot_start_a_replacement_room(self):
        target, *args = self.schedule_game()
        self.command(self.host, "LEAVE")
        self.command(self.peer, "LEAVE")
        replacement = self.reuse_id()
        # Run the delayed callback but make any wait nonblocking even on old code.
        with patch.object(threading.Event, "wait", return_value=True):
            target(*args)
        new_room = self.server.rooms[self.room_id]
        self.assertEqual(new_room["status"], "waiting")
        self.assertEqual(new_room["question_index"], -1)
        self.assertFalse(any(m.get("event") == "question" for m in replacement.messages))

    def test_worker_at_deadline_cannot_score_or_advance_reused_id(self):
        replacement = None

        def deadline_race(timeout):
            nonlocal replacement
            if replacement is not None:
                return True
            self.command(self.host, "LEAVE")
            self.command(self.peer, "LEAVE")
            replacement = self.reuse_id()
            # Model a timeout winning the race with the cancellation signal.
            return False

        target, *args = self.schedule_game()
        with patch.object(threading.Event, "wait", side_effect=deadline_race):
            target(*args)
        self.assertEqual(self.server.rooms[self.room_id]["question_index"], -1)
        self.assertEqual(self.server.rooms[self.room_id]["scores"], {})
        self.assertFalse(any(m.get("event") in ("question", "question_result", "leaderboard")
                             for m in replacement.messages))

    def test_last_remaining_player_finishes_and_room_is_retained(self):
        rounds = 0

        def answer_and_expire(timeout):
            nonlocal rounds
            if rounds == 0:
                self.command(self.host, "LEAVE")
            q = self.server.quiz_by_id["network-basics"]["questions"][rounds]
            self.command(self.peer, "ANSWER", room_id=self.room_id,
                         question_id=q["question_id"], answer=q["answer"])
            rounds += 1
            return False

        target, *args = self.schedule_game()
        with patch.object(threading.Event, "wait", side_effect=answer_and_expire):
            target(*args)
        self.assertEqual(rounds, 5)
        self.assertIs(self.server.rooms[self.room_id], self.room)
        self.assertEqual(self.room["status"], "finished")
        board = next(m["leaderboard"] for m in self.peer.messages if m.get("event") == "leaderboard")
        self.assertEqual([(r["user_id"], r["score"]) for r in board], [("peer", 500)])

    def test_shutdown_wakes_room_wait_without_publishing_an_answer(self):
        worker = self.start_game_thread()
        self.wait_for_question()
        self.server.shutdown()
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertFalse(any(m.get("event") == "question_result" for m in self.peer.messages))


if __name__ == "__main__":
    unittest.main()
