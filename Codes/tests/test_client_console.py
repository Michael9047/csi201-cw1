import contextlib
import io
import queue
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import QuizClient


class ClientConsoleTests(unittest.TestCase):
    def make_client(self):
        client = QuizClient.__new__(QuizClient)
        client.events = queue.Queue()
        client.running = True
        client.current_question = None
        client.room_id = None
        client.state_lock = threading.Lock()
        return client

    def test_new_question_displays_without_enter(self):
        client = self.make_client()
        client.room_id = "ABC123"
        class BlockedInput:
            def readline(self):
                release.wait(2)
                return ""
        release = threading.Event()
        output = io.StringIO()
        question = {"event": "question", "room_id": "ABC123", "number": 1, "total": 5,
                    "question": {"question_id": "Q1", "text": "Live question",
                                 "options": {k: k for k in "ABCD"}, "time_limit": 5, "points": 10}}
        # The console must keep rendering while stdin is waiting for a line.
        console = getattr(client, "run_console", None)
        self.assertIsNotNone(console, "client needs an event-aware console loop")
        with contextlib.redirect_stdout(output):
            worker = threading.Thread(target=console, args=(BlockedInput(),))
            worker.start()
            try:
                client.events.put(question)
                deadline = time.monotonic() + 1
                while "Live question" not in output.getvalue() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertIn("Live question", output.getvalue())
            finally:
                client.running = False
                release.set()
                worker.join(2)

    def test_answer_includes_displayed_room_and_question(self):
        client = self.make_client()
        client.current_question = ("ABC123", "Q2")
        requests = []
        def request(op, **fields):
            requests.append((op, fields))
            return {"message": "Answer accepted"}
        client.request = request
        with contextlib.redirect_stdout(io.StringIO()):
            client.command("answer B")
        self.assertEqual(requests, [("ANSWER", {"room_id": "ABC123", "question_id": "Q2", "answer": "B"})])

    def test_queued_answer_retains_its_original_question(self):
        client = self.make_client()
        client.current_question = ("ABC123", "Q3")
        requests = []
        def request(op, **fields):
            requests.append(fields)
            return {"message": "Answer accepted"}
        client.request = request
        with contextlib.redirect_stdout(io.StringIO()):
            client.command("answer B", ("ABC123", "Q2"), captured=True)
        self.assertEqual(requests[0]["question_id"], "Q2")

    def test_terminal_control_sequences_are_not_printed(self):
        from client import terminal_text
        self.assertNotIn("\x1b", terminal_text("name\x1b[2J\r\n"))

    def test_events_from_a_room_already_left_are_ignored(self):
        client = self.make_client()
        client.events.put({"event": "participant_joined", "room_id": "OLD123", "user_id": "old_player"})
        with contextlib.redirect_stdout(io.StringIO()) as output:
            client.show_events()
        self.assertNotIn("old_player", output.getvalue())


if __name__ == "__main__":
    unittest.main()
