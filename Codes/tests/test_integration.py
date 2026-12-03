"""Real raw-TCP tests of the submitted pair, runnable inside the official image.

No external packages, Internet access or Docker command are used by these tests.
Generated test banks retain the required minimum five questions and five seconds.
"""
import json
import os
import queue
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from client import QuizClient
from protocol import encode_message


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError("Timed out waiting for condition")


def event(client, name, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            message = client.events.get(timeout=max(.01, deadline - time.monotonic()))
        except queue.Empty:
            break
        if message.get("event") == name:
            return message
        if message.get("event") == "connection_closed":
            raise AssertionError("Connection closed unexpectedly")
    raise AssertionError(f"Missing {name} event")


class RunningServer:
    def __init__(self):
        self.temp = tempfile.TemporaryDirectory()
        bank = json.loads((ROOT / "questions.json").read_text())
        for quiz, points in zip(bank["quizzes"], ((1, 7, 1000, 23, 61), (19, 2, 333, 700, 5))):
            for question, value in zip(quiz["questions"], points):
                question["time_limit"] = 5
                question["points"] = value
        self.bank = bank
        path = Path(self.temp.name)
        (path / "questions.json").write_text(json.dumps(bank))
        self.log_path = path / "server.log"
        self.log = self.log_path.open("w")
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            self.port = reserve.getsockname()[1]
        self.process = subprocess.Popen(
            [sys.executable, "-B", "server.py", "--host", "127.0.0.1", "--port", str(self.port),
             "--questions", str(path / "questions.json")], cwd=ROOT,
            stdout=self.log, stderr=subprocess.STDOUT)
        try:
            wait_until(lambda: "SERVER_READY" in self.log_path.read_text())
        except Exception:
            self.close()
            raise

    def connect(self, uid, name=None):
        return QuizClient("127.0.0.1", self.port, uid, name if name is not None else uid.title())

    def stop(self):
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
                raise AssertionError("Server did not stop cleanly on Ctrl+C")
        self.log.flush()
        text = self.log_path.read_text()
        if self.process.returncode != 0 or "Traceback" in text or "Exception in thread" in text:
            raise AssertionError(f"Server failed ({self.process.returncode}): {text}")

    def close(self):
        try:
            self.stop()
        finally:
            self.log.close()
            self.temp.cleanup()


class TCPIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.server = RunningServer()
        self.addCleanup(self.server.close)
        self.clients = []

    def connect(self, uid, name=None):
        client = self.server.connect(uid, name)
        self.clients.append(client)
        self.addCleanup(client.close)
        return client

    def test_ten_paired_clients_two_rooms_complete_tournament(self):
        # Deliberately differ from ID sort order, including mixed-case ties.
        user_ids = ["zeta", "alpha", "Alpha", "beta", "Beta",
                    "omega", "gamma", "Gamma", "delta", "Delta"]
        clients = [self.connect(uid, f"Player {i}") for i, uid in enumerate(user_ids)]
        room_ids = []
        for offset, quiz in zip((0, 5), self.server.bank["quizzes"]):
            room = clients[offset].request("CREATE_ROOM", quiz_id=quiz["quiz_id"])["room_id"]
            room_ids.append(room)
            for client in clients[offset + 1:offset + 5]:
                client.request("JOIN_ROOM", room_id=room)
            for client in clients[offset:offset + 5]:
                client.request("READY")
            clients[offset].request("START")

        previous_ids = [None] * 10
        for index in range(5):
            for i, client in enumerate(clients):
                message = event(client, "question")
                q = message["question"]
                self.assertEqual(message["room_id"], room_ids[i // 5])
                self.assertEqual(q["question_id"], self.server.bank["quizzes"][i // 5]["questions"][index]["question_id"])
                self.assertNotIn("answer", q)
                configured = self.server.bank["quizzes"][i // 5]["questions"][index]
                self.assertEqual(q["points"], configured["points"])
                self.assertEqual(q["time_limit"], configured["time_limit"])
                fields = dict(room_id=message["room_id"], question_id=q["question_id"])
                if previous_ids[i]:
                    with self.assertRaises(RuntimeError):
                        client.request("ANSWER", **{**fields, "question_id": previous_ids[i]}, answer="A")
                correct = self.server.bank["quizzes"][i // 5]["questions"][index]["answer"]
                role = i % 5
                if role != 2:  # Missing answer must receive zero.
                    answer = next(c for c in "ABCD" if c != correct) if role == 1 else correct
                    client.request("ANSWER", **fields, answer=answer)
                    with self.assertRaises(RuntimeError):
                        client.request("ANSWER", **fields, answer=answer)
                previous_ids[i] = q["question_id"]
            for i, client in enumerate(clients):
                result = event(client, "question_result")
                self.assertEqual(result["room_id"], room_ids[i // 5])
                self.assertEqual(result["question_id"], previous_ids[i])
                scores = {r["user_id"]: r["score"] for r in result["results"]}
                offset = (i // 5) * 5
                questions = self.server.bank["quizzes"][i // 5]["questions"]
                total = sum(q["points"] for q in questions[:index + 1])
                expected = {user_ids[j]: 0 if j % 5 in (1, 2) else total
                            for j in range(offset, offset + 5)}
                self.assertEqual(scores, expected)
                self.assertEqual(result["points"], questions[index]["points"])
                rows = {r["user_id"]: r for r in result["results"]}
                for j in range(offset, offset + 5):
                    row = rows[user_ids[j]]
                    self.assertEqual(row["correct"], j % 5 not in (1, 2))
                    if j % 5 == 2:
                        self.assertIsNone(row["answer"])
                if index == 0:
                    with self.assertRaises(RuntimeError):
                        client.request("ANSWER", room_id=room_ids[i // 5],
                                       question_id=previous_ids[i], answer="A")
        for i, client in enumerate(clients):
            board = event(client, "leaderboard")["leaderboard"]
            offset = (i // 5) * 5
            total = sum(q["points"] for q in self.server.bank["quizzes"][i // 5]["questions"])
            expected = [(user_ids[j], 0 if j % 5 in (1, 2) else total)
                        for j in range(offset, offset + 5)]
            expected.sort(key=lambda row: (-row[1], row[0]))
            self.assertEqual([(r["user_id"], r["score"]) for r in board], expected)
            event(client, "game_finished")

    def test_raw_fragmentation_malformed_fields_and_recovery(self):
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=2) as sock:
            stream = sock.makefile("rb")
            self.addCleanup(stream.close)
            login = encode_message(dict(request_id="login", op="HELLO", user_id="raw", name="Raw"))
            for chunk in (login[:2], login[2:11], login[11:]):
                sock.sendall(chunk)
            self.assertTrue(json.loads(stream.readline())["ok"])
            messages = [b'[]\n', b'{"request_id":"bad","op":"JOIN_ROOM","room_id":42}\n',
                        b'{"request_id":"next","op":"LIST_QUIZZES"}\n']
            sock.sendall(b"".join(messages))
            self.assertEqual(json.loads(stream.readline())["type"], "error")
            self.assertFalse(json.loads(stream.readline())["ok"])
            self.assertEqual(json.loads(stream.readline())["request_id"], "next")

    def test_disconnect_host_migration_identity_release_and_quit(self):
        alice, bob = self.connect("alice"), self.connect("bob")
        with self.assertRaises(RuntimeError):
            self.server.connect("alice")
        room = alice.request("CREATE_ROOM", quiz_id="network-basics")["room_id"]
        bob.request("JOIN_ROOM", room_id=room)
        alice.close()
        self.assertEqual(event(bob, "host_changed")["host"], "bob")
        # Receiving host_changed proves the old session has been removed.
        replacement = self.connect("alice")
        self.assertTrue(replacement.request("LIST_QUIZZES")["ok"])
        self.assertEqual(bob.request("QUIT")["message"], "Goodbye")

    def test_display_name_is_unique_after_trimming_and_released_on_disconnect(self):
        alice = QuizClient("127.0.0.1", self.server.port, "alice", "  Same Name  ")
        self.addCleanup(alice.close)
        bob = self.connect("bob")
        room = alice.request("CREATE_ROOM", quiz_id="network-basics")["room_id"]
        bob.request("JOIN_ROOM", room_id=room)
        names = {p["user_id"]: p["name"] for p in bob.request("PARTICIPANTS")["participants"]}
        self.assertEqual(names["alice"], "Same Name")
        for name in ("Same Name", " Same Name "):
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, "display name is already active"):
                QuizClient("127.0.0.1", self.server.port, "candidate", name)
        # A rejected login must not reserve its otherwise valid user ID.
        candidate = QuizClient("127.0.0.1", self.server.port, "candidate", "Another Name")
        self.addCleanup(candidate.close)
        # Name comparison, like ID comparison, is case-sensitive.
        distinct = QuizClient("127.0.0.1", self.server.port, "distinct", "same name")
        self.addCleanup(distinct.close)
        alice.close()
        self.assertEqual(event(bob, "host_changed")["host"], "bob")
        replacement = QuizClient("127.0.0.1", self.server.port, "replacement", "Same Name")
        self.addCleanup(replacement.close)
        self.assertTrue(replacement.request("LIST_QUIZZES")["ok"])

    def test_shutdown_closes_prelogin_and_authenticated_sockets(self):
        client = self.connect("active")
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=2) as prelogin:
            prelogin.sendall(b'{"request_id":"x","op":"LIST_QUIZZES"}\n')
            self.assertTrue(prelogin.recv(4096))
            self.server.stop()
            self.assertEqual(prelogin.recv(4096), b"")
        event(client, "connection_closed")
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", self.server.port))

    def test_cli_question_appears_with_idle_stdin_and_exits_on_shutdown(self):
        # Actual submitted CLI, with its stdin left open and no Enter after start.
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "cli.log"
            with output.open("w") as log:
                process = subprocess.Popen([sys.executable, "-B", "client.py", "--server", "127.0.0.1",
                    "--port", str(self.server.port), "--id", "terminal", "--name", "Terminal"],
                    cwd=ROOT, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                    env={**os.environ, "PYTHONUNBUFFERED": "1"})
                try:
                    wait_until(lambda: "Connected." in output.read_text())
                    host = self.connect("host")
                    room = host.request("CREATE_ROOM", quiz_id="network-basics")["room_id"]
                    process.stdin.write(f"join {room}\nready\n".encode())
                    process.stdin.flush()
                    wait_until(lambda: len(host.request("PARTICIPANTS")["participants"]) == 2)
                    wait_until(lambda: all(p["ready"] for p in host.request("PARTICIPANTS")["participants"] if p["user_id"] == "terminal"))
                    host.request("READY")
                    host.request("START")
                    wait_until(lambda: "QUESTION 1/5" in output.read_text())
                    process.stdin.write(b"answer NET001 B\n")
                    process.stdin.flush()
                    wait_until(lambda: "[ANSWER] Answer accepted" in output.read_text())
                    self.server.stop()
                    process.wait(timeout=4)
                    self.assertEqual(process.returncode, 0, output.read_text())
                    self.assertNotIn("Fatal Python error", output.read_text())
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                    process.stdin.close()


if __name__ == "__main__":
    unittest.main()
