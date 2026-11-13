"""Repeatable protocol, validation and paired-system checks."""
import copy
import json
import os
from pathlib import Path
import queue
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from time import monotonic
import unittest

from protocol import Decoder, ProtocolError, encode
from question_bank import load_bank

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "questions.json"


def reserve_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(rid, action, **data):
    return {"v": 1, "kind": "request", "rid": rid, "action": action, "data": data}


class Wire:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), 3)
        self.decoder = Decoder()
        self.messages = []
        self.rid = 0

    def close(self):
        self.sock.close()

    def receive(self, predicate, timeout=4):
        deadline = monotonic() + timeout
        while True:
            for i, message in enumerate(self.messages):
                if predicate(message):
                    return self.messages.pop(i)
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Expected message absent; buffered {self.messages!r}")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(8192)
            if not chunk:
                raise EOFError("Server closed the test connection")
            self.messages.extend(self.decoder.feed(chunk))

    def send(self, action, **data):
        self.rid += 1
        self.sock.sendall(encode(request(self.rid, action, **data)))
        return self.receive(lambda message: message.get("rid") == self.rid)

    def call(self, action, **data):
        message = self.send(action, **data)
        if message["kind"] != "reply":
            raise AssertionError(message)
        return message["data"]

    def event(self, action, timeout=4):
        return self.receive(
            lambda message: message["kind"] == "event" and message["action"] == action,
            timeout,
        )["data"]


class Process:
    def __init__(self, script, *args):
        self.process = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / script), *args],
            cwd=ROOT, text=True, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        self.lines = queue.Queue()
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        for line in self.process.stdout:
            self.lines.put(line.rstrip("\n"))
        self.lines.put(None)

    def expect(self, fragment, timeout=5):
        deadline = monotonic() + timeout
        seen = []
        while True:
            try:
                line = self.lines.get(timeout=max(0, deadline - monotonic()))
            except queue.Empty:
                raise AssertionError(f"Expected {fragment!r}; saw {seen!r}") from None
            if line is None:
                raise AssertionError(f"Process exited; expected {fragment!r}; saw {seen!r}")
            if fragment in line:
                return line
            seen.append(line)

    def write(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self.process.stdin.close()
        self.reader.join(3)
        self.process.stdout.close()


class TestProtocol(unittest.TestCase):
    def test_fragmented_and_coalesced_frames(self):
        messages = [request(1, "login", name="玩家", id="a"), request(2, "rooms")]
        encoded = b"".join(map(encode, messages))
        decoder = Decoder()
        recovered = []
        for chunk in (encoded[:1], encoded[1:5], encoded[5:]):
            recovered.extend(decoder.feed(chunk))
        self.assertEqual(recovered, messages)

    def test_invalid_length_encoding_and_json_type(self):
        for frame in (struct.pack("!I", 0), b"\x00\x00\x00\x01\xff",
                      b"\x00\x00\x00\x02[]"):
            with self.subTest(frame=frame), self.assertRaises(ProtocolError):
                list(Decoder().feed(frame))


class TestBank(unittest.TestCase):
    def test_fixture_and_forward_compatible_members(self):
        self.assertGreaterEqual(len(load_bank(FIXTURE)), 2)
        raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
        raw["extra"] = {"anything": True}
        raw["quizzes"][0]["questions"][0]["new_field"] = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bank.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            self.assertEqual(load_bank(path), load_bank(FIXTURE))

    def test_startup_rejects_missing_malformed_and_invalid_banks(self):
        base = json.loads(FIXTURE.read_text(encoding="utf-8"))
        invalid = copy.deepcopy(base)
        invalid["quizzes"][1]["questions"][0]["question_id"] = (
            invalid["quizzes"][0]["questions"][0]["question_id"]
        )
        wrong_type = copy.deepcopy(base)
        wrong_type["schema_version"] = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bank.json"
            for payload in (None, b"{", b"", b" " * 1_000_001,
                            json.dumps(invalid).encode(), json.dumps(wrong_type).encode()):
                with self.subTest(size=len(payload) if payload is not None else None):
                    if payload is not None:
                        path.write_bytes(payload)
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "server.py"), "--host", "127.0.0.1",
                         "--port", str(reserve_port()), "--questions", str(path)],
                        capture_output=True, text=True, timeout=4,
                    )
                    self.assertEqual(result.returncode, 2, result)
                    self.assertIn("QUESTION_BANK_ERROR", result.stderr)
                    self.assertNotIn("SERVER_READY", result.stdout)


class TestSystem(unittest.TestCase):
    def setUp(self):
        self.port = reserve_port()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.bank_path = Path(self.temporary.name) / "bank.json"
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.quizzes = fixture["quizzes"][:2]
        fixture["quizzes"] = self.quizzes
        for quiz in self.quizzes:
            quiz["questions"] = quiz["questions"][:5]
            for question in quiz["questions"]:
                question["time_limit"] = 5
        self.bank_path.write_text(json.dumps(fixture), encoding="utf-8")
        self.server = Process("server.py", "--host", "127.0.0.1", "--port",
                              str(self.port), "--questions", str(self.bank_path))
        self.addCleanup(self.server.stop)
        self.server.expect("SERVER_READY")

    def wire(self, number=None):
        wire = Wire(self.port)
        self.addCleanup(wire.close)
        if number is not None:
            wire.call("login", id=str(number), name=f"Player {number}")
        return wire

    def cli(self, number):
        client = Process("client.py", "--server", "127.0.0.1", "--port", str(self.port),
                         "--id", str(number), "--name", f"CLI {number}")
        self.addCleanup(client.stop)
        client.expect("Connected as")
        return client

    def test_identity_catalogue_invalid_frame_and_clean_shutdown(self):
        a, b = self.wire(1), self.wire()
        self.assertEqual(b.send("login", id="1", name="Other")["data"]["code"],
                         "DUPLICATE_ID")
        self.assertEqual(b.send("login", id="2", name="PLAYER 1")["data"]["code"],
                         "DUPLICATE_NAME")
        quizzes = a.call("quizzes")["quizzes"]
        self.assertEqual([item["quiz_id"] for item in quizzes],
                         [item["quiz_id"] for item in self.quizzes])
        self.assertEqual(set(quizzes[0]), {"quiz_id", "title", "description", "count"})
        self.assertEqual(a.send("nonsense")["data"]["code"], "UNKNOWN_ACTION")
        b.sock.sendall(encode({"v": 1, "rid": 99}) + struct.pack("!I", 0))
        invalid = b.receive(lambda message: message.get("rid") == 99)
        frame = b.receive(lambda message: message["data"].get("code") == "INVALID_FRAME")
        self.assertEqual(invalid["data"]["code"], "INVALID_REQUEST")
        self.assertIsNone(frame["rid"])
        self.assertEqual(b.sock.recv(1), b"")
        self.assertEqual(a.call("rooms"), {"rooms": []})
        self.server.process.send_signal(signal.SIGINT)
        self.server.expect("SERVER_STOPPED")
        self.assertEqual(self.server.process.wait(timeout=3), 0)
        self.assertEqual(a.sock.recv(1), b"")
        with socket.socket() as replacement:
            replacement.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            replacement.bind(("127.0.0.1", self.port))

    def test_two_cli_processes_complete_quiz(self):
        a, b = self.cli(1), self.cli(2)
        a.write("/quizzes")
        a.expect("Quizzes:")
        a.write("/create geography")
        code = a.expect("Room ").split()[1]
        b.write(f"/join {code}")
        b.expect(f"Room {code}")
        a.write("/ready")
        a.expect("CLI 1 [1] — ready")
        b.write("/ready")
        a.expect("CLI 2 [2] — ready")
        a.write("/start")
        for i, question in enumerate(self.quizzes[0]["questions"], 1):
            for client in (a, b):
                client.expect(f"Question {i}/5")
            a.write(question["answer"].lower())
            b.write("/answer A")
            a.expect(f"Result for question {i}")
            a.expect(f"Points: {question['points']}.")
            b.expect("Correct:")
        for client in (a, b):
            client.expect("Quiz finished.")
            client.expect("Final standings")
            client.write("/quit")
            client.expect("Disconnected.")
            self.assertEqual(client.process.wait(timeout=3), 0)

    def test_ten_cli_processes_receive_only_their_room_questions(self):
        clients = [self.cli(i) for i in range(10)]
        groups = [clients[:5], clients[5:]]
        for group, quiz in zip(groups, self.quizzes):
            host = group[0]
            host.write(f"/create {quiz['quiz_id']}")
            code = host.expect("Room ").split()[1]
            for player in group[1:]:
                player.write(f"/join {code}")
                player.expect(f"Room {code}")
            for player in group:
                number = clients.index(player)
                player.write("/ready")
                host.expect(f"CLI {number} [{number}] — ready")
        for group in groups:
            group[0].write("/start")
        for group, quiz in zip(groups, self.quizzes):
            for player in group:
                player.expect("Question 1/5")
                player.expect(quiz["questions"][0]["text"])
                player.write(f"/answer {quiz['questions'][0]['answer']}")
        for group, quiz in zip(groups, self.quizzes):
            for player in group:
                player.expect(f"Points: {quiz['questions'][0]['points']}.")
                player.expect("Question 2/5")
                player.expect(quiz["questions"][1]["text"])
                player.write("/quit")
                player.expect("Disconnected.")
                self.assertEqual(player.process.wait(timeout=3), 0)

    def test_ten_clients_two_rooms_deadlines_disconnect_and_isolation(self):
        users = [self.wire(i) for i in range(10)]
        groups = [users[:5], users[5:]]
        codes = []
        for group, quiz in zip(groups, self.quizzes):
            host = group[0]
            code = host.call("create", quiz_id=quiz["quiz_id"])["code"]
            codes.append(code)
            for player in group[1:]:
                player.call("join", code=code)
            self.assertEqual(host.send("start")["data"]["code"], "NOT_READY")
            for player in group:
                player.call("ready", ready=True)
            self.assertEqual(group[1].send("start")["data"]["code"], "NOT_HOST")
        for group in groups:
            group[0].call("start")
        first_questions = []
        for group, code, quiz in zip(groups, codes, self.quizzes):
            question = quiz["questions"][0]
            for player in group:
                event = player.event("question")
                self.assertEqual((event["code"], event["question_id"]),
                                 (code, question["question_id"]))
                self.assertNotIn("answer", event)
                self.assertNotIn("correct_answer", event)
            first_questions.append(question)
        host, other = groups[0][0], groups[1][0]
        question = first_questions[0]
        host.call("answer", question_id=question["question_id"], answer=question["answer"])
        duplicate = host.send("answer", question_id=question["question_id"], answer="A")
        self.assertEqual(duplicate["data"]["code"], "DUPLICATE_ANSWER")
        self.assertEqual(other.send("answer", question_id=question["question_id"],
                                    answer="A")["data"]["code"], "QUESTION_MISMATCH")
        groups[1][0].close()
        room = groups[1][1].call("players")
        if room["host"] == "5":
            room = groups[1][1].receive(
                lambda msg: msg.get("action") == "room" and msg["data"]["host"] == "6"
            )["data"]
        self.assertEqual(room["host"], "6")
        result = host.event("result", timeout=7)
        self.assertEqual(result["points_awarded"], question["points"])
        self.assertEqual(groups[0][1].event("result")["points_awarded"], 0)
        late = host.send("answer", question_id=question["question_id"], answer="A")
        self.assertIn(late["data"]["code"], ("QUESTION_CLOSED", "QUESTION_MISMATCH"))
        result2 = groups[1][1].event("result")
        self.assertEqual(result2["code"], codes[1])
        self.assertTrue(all(row["score"] == 0 for row in result2["standings"]))
        for group, code in ((groups[0], codes[0]), (groups[1][1:], codes[1])):
            for player in group:
                self.assertEqual(player.event("question")["code"], code)


if __name__ == "__main__":
    unittest.main()
