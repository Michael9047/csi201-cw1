#!/usr/bin/env python3
"""Reference TCP quiz server for CSI201 Coursework I (Python 3.12 stdlib only)."""
import argparse
import queue
import socket
import sys
import threading
import time
import uuid
from pathlib import Path
from protocol import LineBuffer, ProtocolError, FrameTooLarge, decode_message, encode_message

MAX_QUESTION_FILE = 1024 * 1024
SOCKET_TIMEOUT = 1.0
OUTBOX_SIZE = 128
VALID_ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

def visible_string(value, low, high):
    return (isinstance(value, str) and low <= len(value.strip()) and len(value) <= high
            and (not value or value.isprintable()))

def valid_identifier(value):
    return visible_string(value, 1, 32) and all(c in VALID_ID_CHARS for c in value)

def load_questions(path):
    """Read and validate the complete question bank before opening the listening socket."""
    p = Path(path)
    with p.open("rb") as stream:
        raw = stream.read(MAX_QUESTION_FILE + 1)
    if not raw or len(raw) > MAX_QUESTION_FILE:
        raise ValueError("Question bank must be non-empty and no larger than 1 MB")
    try:
        data = decode_message(raw)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid UTF-8 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Top-level JSON value must be an object")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("schema_version must be integer 1")
    quizzes = data.get("quizzes")
    if not isinstance(quizzes, list) or not 1 <= len(quizzes) <= 20:
        raise ValueError("quizzes must be an array containing 1 to 20 quizzes")
    quiz_ids, question_ids = set(), set()
    for qi, quiz in enumerate(quizzes, 1):
        if not isinstance(quiz, dict):
            raise ValueError(f"Quiz {qi} must be an object")
        qid = quiz.get("quiz_id")
        if not valid_identifier(qid) or qid in quiz_ids:
            raise ValueError(f"Quiz {qi}: invalid or duplicate quiz_id")
        quiz_ids.add(qid)
        if not visible_string(quiz.get("title"), 1, 100):
            raise ValueError(f"Quiz {qid}: title must contain 1 to 100 printable characters")
        if not visible_string(quiz.get("description"), 0, 300):
            raise ValueError(f"Quiz {qid}: description must contain 0 to 300 printable characters")
        questions = quiz.get("questions")
        if not isinstance(questions, list) or not 5 <= len(questions) <= 50:
            raise ValueError(f"Quiz {qid}: questions must contain 5 to 50 items")
        for ni, q in enumerate(questions, 1):
            if not isinstance(q, dict):
                raise ValueError(f"Quiz {qid}, question {ni}: must be an object")
            qid2 = q.get("question_id")
            if not valid_identifier(qid2) or qid2 in question_ids:
                raise ValueError(f"Quiz {qid}, question {ni}: invalid or duplicate question_id")
            question_ids.add(qid2)
            if not visible_string(q.get("text"), 1, 500):
                raise ValueError(f"Question {qid2}: text must contain 1 to 500 printable characters")
            opts = q.get("options")
            if not isinstance(opts, dict) or set(opts) != {"A", "B", "C", "D"}:
                raise ValueError(f"Question {qid2}: options must contain exactly A, B, C and D")
            if not all(visible_string(opts[k], 1, 200) for k in "ABCD"):
                raise ValueError(f"Question {qid2}: every option must contain 1 to 200 printable characters")
            if q.get("answer") not in ("A", "B", "C", "D"):
                raise ValueError(f"Question {qid2}: answer must be A, B, C or D")
            if type(q.get("time_limit")) is not int or not 5 <= q["time_limit"] <= 60:
                raise ValueError(f"Question {qid2}: time_limit must be an integer from 5 to 60")
            if type(q.get("points")) is not int or not 1 <= q["points"] <= 1000:
                raise ValueError(f"Question {qid2}: points must be an integer from 1 to 1000")
    return quizzes

class Client:
    def __init__(self, sock, address):
        self.sock = sock
        self.address = address
        self.user_id = None
        self.name = None
        self.room_id = None
        self.alive = True
        self.closing = False
        self.outgoing = queue.Queue(maxsize=OUTBOX_SIZE)
        self.sock.settimeout(SOCKET_TIMEOUT)
        self.writer = threading.Thread(target=self.write_messages, daemon=True)
        self.writer.start()

    def send(self, message):
        """Enqueue without waiting for socket I/O, even under the state lock."""
        if self.alive and not self.closing:
            try:
                self.outgoing.put_nowait(encode_message(message))
            except queue.Full:
                self.close()

    def finish(self):
        """Flush queued replies before closing a normal QUIT connection."""
        self.closing = True
        try:
            self.outgoing.put_nowait(None)
        except queue.Full:
            self.close()

    def write_messages(self):
        try:
            while self.alive:
                try:
                    payload = self.outgoing.get(timeout=0.2)
                except queue.Empty:
                    continue
                if payload is None:
                    break
                self.sock.sendall(payload)
        except OSError:
            pass
        finally:
            self.close()

    def close(self):
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

class QuizServer:
    def __init__(self, host, port, question_path):
        self.host, self.port = host, port
        self.quizzes = load_questions(question_path)
        self.quiz_by_id = {q["quiz_id"]: q for q in self.quizzes}
        self.clients = {}
        self.connections = set()  # Includes sockets that have not logged in yet.
        self.rooms = {}
        self.lock = threading.RLock()
        self.listener = None
        self.stopping = threading.Event()
        self.workers = set()

    def start_worker(self, target, *args):
        def run():
            try:
                target(*args)
            finally:
                with self.lock:
                    self.workers.discard(threading.current_thread())
        worker = threading.Thread(target=run, daemon=True)
        with self.lock:
            if self.stopping.is_set():
                return
            self.workers.add(worker)
            worker.start()

    def response(self, client, request_id, ok, **fields):
        client.send({"type": "response", "request_id": request_id, "ok": ok, **fields})

    def event(self, client, event_name, **fields):
        client.send({"type": "event", "event": event_name, **fields})

    def broadcast(self, room, event_name, **fields):
        for c in list(room["players"].values()):
            self.event(c, event_name, room_id=room["room_id"], **fields)

    def cleanup_client(self, client):
        with self.lock:
            if client.user_id and self.clients.get(client.user_id) is client:
                del self.clients[client.user_id]
            self.leave_room(client)
            self.connections.discard(client)
        client.close()

    def handle(self, c, msg):
        rid = msg.get("request_id")
        op = msg.get("op")
        valid_rid = (isinstance(rid, str) and 1 <= len(rid) <= 128 and rid.isprintable()
                     or type(rid) is int and 0 <= rid <= 2**63 - 1)
        if not valid_rid or not isinstance(op, str) or not 1 <= len(op) <= 32:
            self.response(c, rid if valid_rid else None, False,
                          error="Each request requires a valid request_id and op")
            return
        with self.lock:
            if op == "HELLO":
                uid, name = msg.get("user_id"), msg.get("name")
                if c.user_id:
                    self.response(c, rid, False, error="Already logged in")
                elif (not valid_identifier(uid) or not visible_string(name, 1, 40)
                      or not name.isprintable()):
                    self.response(c, rid, False, error="Invalid user ID or display name")
                elif uid in self.clients:
                    self.response(c, rid, False, error="This user ID is already active")
                elif any(other.name == name.strip() for other in self.clients.values()):
                    self.response(c, rid, False, error="This display name is already active")
                else:
                    c.user_id, c.name = uid, name.strip()
                    self.clients[uid] = c
                    self.response(c, rid, True, message=f"Welcome, {c.name}")
                return
            if not c.user_id:
                self.response(c, rid, False, error="Please log in first")
                return

            if op == "LIST_QUIZZES":
                items = [{"quiz_id": q["quiz_id"], "title": q["title"],
                          "description": q["description"], "question_count": len(q["questions"])}
                         for q in self.quizzes]
                self.response(c, rid, True, quizzes=items)

            elif op == "CREATE_ROOM":
                quiz_id = msg.get("quiz_id")
                if not valid_identifier(quiz_id) or quiz_id not in self.quiz_by_id:
                    self.response(c, rid, False, error="Unknown quiz_id")
                elif c.room_id:
                    self.response(c, rid, False, error="Leave your current room first")
                else:
                    room_id = uuid.uuid4().hex[:6].upper()
                    while room_id in self.rooms:
                        room_id = uuid.uuid4().hex[:6].upper()
                    room = {"room_id": room_id, "quiz_id": quiz_id, "host": c.user_id,
                            "players": {c.user_id: c}, "ready": set(), "status": "waiting",
                            "closed": False, "scores": {}, "answers": {}, "question_index": -1,
                            "deadline": 0, "cancelled": threading.Event()}
                    self.rooms[room_id] = room
                    c.room_id = room_id
                    self.response(c, rid, True, room_id=room_id, message="Room created; you are host")

            elif op == "LIST_ROOMS":
                rooms = [{"room_id": r["room_id"], "quiz_id": r["quiz_id"],
                          "host": r["host"], "players": len(r["players"]), "status": r["status"]}
                         for r in self.rooms.values() if r["status"] == "waiting"]
                self.response(c, rid, True, rooms=rooms)

            elif op == "JOIN_ROOM":
                room_id = msg.get("room_id")
                if not valid_identifier(room_id):
                    self.response(c, rid, False, error="Invalid room_id")
                    return
                room_id = room_id.upper()
                room = self.rooms.get(room_id)
                if c.room_id:
                    self.response(c, rid, False, error="Leave your current room first")
                elif not room or room["status"] != "waiting":
                    self.response(c, rid, False, error="Room not found or no longer joinable")
                else:
                    room["players"][c.user_id] = c
                    room["scores"][c.user_id] = 0
                    c.room_id = room_id
                    self.response(c, rid, True, room_id=room_id, message="Joined room")
                    self.broadcast(room, "participant_joined", user_id=c.user_id, name=c.name)

            elif op == "PARTICIPANTS":
                room = self.rooms.get(c.room_id)
                if not room:
                    self.response(c, rid, False, error="You are not in a room")
                else:
                    self.response(c, rid, True, host=room["host"],
                                  participants=[{"user_id": x, "name": p.name,
                                                 "ready": x in room["ready"],
                                                 "score": room["scores"].get(x, 0)}
                                                for x, p in room["players"].items()])

            elif op == "READY":
                room = self.rooms.get(c.room_id)
                if not room or room["status"] != "waiting":
                    self.response(c, rid, False, error="Room is not waiting")
                else:
                    room["ready"].add(c.user_id)
                    self.response(c, rid, True, message="You are ready")
                    self.broadcast(room, "ready_changed", user_id=c.user_id)

            elif op == "START":
                room = self.rooms.get(c.room_id)
                if not room:
                    self.response(c, rid, False, error="You are not in a room")
                elif c.user_id != room["host"]:
                    self.response(c, rid, False, error="Only the host can start")
                elif room["status"] != "waiting":
                    self.response(c, rid, False, error="Room has already started")
                elif len(room["players"]) < 2:
                    self.response(c, rid, False, error="At least two players are required")
                elif len(room["ready"]) != len(room["players"]):
                    self.response(c, rid, False, error="Every player must be ready")
                else:
                    room["status"] = "playing"
                    room["scores"] = {uid: 0 for uid in room["players"]}
                    self.response(c, rid, True, message="Tournament started")
                    self.broadcast(room, "game_started")
                    # Bind the worker to this room instance, even before it starts.
                    self.start_worker(self.run_game, room)

            elif op == "ANSWER":
                room = self.rooms.get(c.room_id)
                answer = msg.get("answer")
                if not room or room["status"] != "playing":
                    self.response(c, rid, False, error="No active question")
                elif (msg.get("room_id") != room["room_id"] or room["question_index"] < 0
                      or msg.get("question_id") != self.quiz_by_id[room["quiz_id"]]
                          ["questions"][room["question_index"]]["question_id"]):
                    self.response(c, rid, False, error="Answer does not match the current room/question")
                elif answer not in ("A", "B", "C", "D"):
                    self.response(c, rid, False, error="Answer must be A, B, C or D")
                elif time.monotonic() >= room["deadline"]:
                    self.response(c, rid, False, error="Answer is late")
                elif c.user_id in room["answers"]:
                    self.response(c, rid, False, error="You have already answered this question")
                else:
                    room["answers"][c.user_id] = answer
                    self.response(c, rid, True, message="Answer accepted",
                                  room_id=room["room_id"], question_id=msg["question_id"])

            elif op == "LEAVE":
                self.response(c, rid, True, message="Leaving room")
                # Cleanup room membership without disconnecting the socket.
                self.leave_room(c)

            elif op == "QUIT":
                self.response(c, rid, True, message="Goodbye")
                c.finish()

            else:
                self.response(c, rid, False, error="Unknown operation")

    def leave_room(self, c):
        with self.lock:
            room = self.rooms.get(c.room_id)
            if room:
                room["players"].pop(c.user_id, None)
                room["ready"].discard(c.user_id)
                self.broadcast(room, "participant_left", user_id=c.user_id)
                if room["host"] == c.user_id and room["players"]:
                    room["host"] = next(iter(room["players"]))
                    self.broadcast(room, "host_changed", host=room["host"])
                if not room["players"]:
                    room["closed"] = True
                    room["cancelled"].set()
                    self.rooms.pop(room["room_id"], None)
            c.room_id = None

    def run_game(self, room):
        room_id = room["room_id"]
        with self.lock:
            if (self.rooms.get(room_id) is not room or room["closed"]
                    or self.stopping.is_set()):
                return
            quiz = self.quiz_by_id[room["quiz_id"]]
        for index, question in enumerate(quiz["questions"]):
            with self.lock:
                if (self.rooms.get(room_id) is not room or room["closed"]
                        or not room["players"] or self.stopping.is_set()):
                    return
                room["question_index"] = index
                room["answers"] = {}
                room["deadline"] = time.monotonic() + question["time_limit"]
                # Deliberately omit the answer field from the transmitted object.
                public_q = {k: question[k] for k in
                            ("question_id", "text", "options", "time_limit", "points")}
                self.broadcast(room, "question", question=public_q, number=index + 1,
                               total=len(quiz["questions"]))
                deadline = room["deadline"]
            if room["cancelled"].wait(max(0, deadline - time.monotonic())):
                return
            with self.lock:
                if (self.rooms.get(room_id) is not room or room["closed"]
                        or self.stopping.is_set()):
                    return
                correct = question["answer"]
                results = []
                for uid, player in list(room["players"].items()):
                    submitted = room["answers"].get(uid)
                    is_correct = submitted == correct
                    if is_correct:
                        room["scores"][uid] = room["scores"].get(uid, 0) + question["points"]
                    results.append({"user_id": uid, "name": player.name,
                                    "answer": submitted, "correct": is_correct,
                                    "score": room["scores"].get(uid, 0)})
                results.sort(key=lambda x: (-x["score"], x["user_id"]))
                self.broadcast(room, "question_result", question_id=question["question_id"],
                               correct_answer=correct,
                               results=results, points=question["points"])
        with self.lock:
            if (self.rooms.get(room_id) is room and not room["closed"]
                    and not self.stopping.is_set()):
                leaderboard = [{"user_id": uid, "name": player.name,
                                "score": room["scores"].get(uid, 0)}
                               for uid, player in room["players"].items()]
                leaderboard.sort(key=lambda x: (-x["score"], x["user_id"]))
                room["status"] = "finished"
                self.broadcast(room, "leaderboard", leaderboard=leaderboard)
                self.broadcast(room, "game_finished")

    def client_thread(self, sock, address):
        c = Client(sock, address)
        with self.lock:
            if self.stopping.is_set():
                c.close()
                return
            self.connections.add(c)
        frames = LineBuffer()
        try:
            while c.alive and not c.closing and not self.stopping.is_set():
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                for raw in frames.feed(chunk):
                    try:
                        msg = decode_message(raw)
                    except ProtocolError:
                        c.send({"type": "error", "error": "Malformed JSON message"})
                        continue
                    self.handle(c, msg)
                    if c.closing or not c.alive:
                        break
        except (OSError, FrameTooLarge):
            pass
        finally:
            if c.closing:
                c.writer.join(SOCKET_TIMEOUT + 0.5)
            self.cleanup_client(c)
            c.writer.join(SOCKET_TIMEOUT + 0.5)

    def serve_forever(self):
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((self.host, self.port))
        self.listener.listen(50)
        self.listener.settimeout(1.0)
        print(f"SERVER_READY {self.host}:{self.port}", flush=True)
        try:
            while not self.stopping.is_set():
                try:
                    sock, address = self.listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if self.stopping.is_set():
                        break
                    raise
                with self.lock:
                    if self.stopping.is_set():
                        sock.close()
                    else:
                        self.start_worker(self.client_thread, sock, address)
        finally:
            self.shutdown()

    def shutdown(self):
        self.stopping.set()
        if self.listener:
            try:
                self.listener.close()
            except OSError:
                pass
        with self.lock:
            # Wake each room independently; abandoning one room never stops others.
            for room in self.rooms.values():
                room["cancelled"].set()
            connections = list(self.connections)
            workers = list(self.workers)
        for c in connections:
            c.close()
        deadline = time.monotonic() + 3
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(max(0, deadline - time.monotonic()))

def main():
    parser = argparse.ArgumentParser(description="Networked Quiz Tournament server")
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--questions", required=True)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        server = QuizServer(args.host, args.port, args.questions)
    except (OSError, ValueError) as exc:
        print(f"QUESTION_BANK_ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
        server.shutdown()
    except OSError as exc:
        print(f"SERVER_ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)

if __name__ == "__main__":
    main()
