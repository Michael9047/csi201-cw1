"""Terminal client for the networked quiz tournament."""
import argparse
import queue
import shlex
import socket
import sys
from threading import Thread

from protocol import Decoder, ProtocolError, VERSION, encode, port_number

COMMANDS = {
    "quizzes": "", "rooms": "", "create": "quiz_id", "join": "code",
    "players": "", "ready": "", "unready": "", "start": "",
    "answer": "answer", "score": "", "leave": "", "quit": "", "help": "",
}
CHOICES = ("A", "B", "C", "D")
DIVIDER = "─" * 56


def terminal_text(value):
    """Render bank strings without allowing terminal control sequences."""
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in value)


def show_standings(rows, user_id, title="Standings"):
    print(f"\n{title}", flush=True)
    for place, row in enumerate(rows, 1):
        you = " (you)" if row["id"] == user_id else ""
        print(f"  {place:>2}. {row['score']:>5} pts  {row['name']} [{row['id']}]{you}",
              flush=True)
    if not rows:
        print("  No scores yet", flush=True)


def show_room(data):
    print(f"\nRoom {data['code']} ({data['quiz_id']}, {data['state']}) "
          f"host={data['host']}", flush=True)
    for row in data["players"]:
        status = "ready" if row["ready"] else "not ready"
        print(f"  {row['name']} [{row['id']}] — {status}", flush=True)


def read_input(events):
    try:
        for line in sys.stdin:
            events.put(("input", line))
    finally:
        events.put(("input", None))


def read_network(sock, events):
    decoder = Decoder()
    try:
        while True:
            try:
                data = sock.recv(8192)
            except socket.timeout:
                continue
            if not data:
                break
            for message in decoder.feed(data):
                events.put(("message", message))
    except (OSError, ProtocolError) as exc:
        events.put(("failure", str(exc)))
    finally:
        events.put(("closed", None))


class TerminalClient:
    def __init__(self, sock):
        self.sock = sock
        self.next_rid = 1
        self.question_id = None
        self.user_id = None
        self.question_number = None

    def send(self, action, data):
        request = {"v": VERSION, "kind": "request", "rid": self.next_rid,
                   "action": action, "data": data}
        self.next_rid += 1
        self.sock.sendall(encode(request))

    def command(self, line):
        try:
            parts = shlex.split(line)
        except ValueError as exc:
            print(f"Input error: {exc}", flush=True)
            return None
        if not parts:
            return None
        if len(parts) == 1 and parts[0].upper() in CHOICES:
            parts = ["answer", parts[0]]
        action = parts[0].removeprefix("/").lower()
        field = COMMANDS.get(action)
        if field is None or len(parts) != 1 + bool(field):
            print("Invalid command or arguments. Type /help.", flush=True)
            return None
        if action == "help":
            for command, argument in COMMANDS.items():
                suffix = f" <{argument}>" if argument else ""
                print(f"/{command}{suffix}", flush=True)
            print("During a question, type A, B, C or D and press Enter.", flush=True)
            return None
        data = {field: parts[1]} if field else {}
        if action in ("ready", "unready"):
            data["ready"] = action == "ready"
            action = "ready"
        elif action == "answer":
            if self.question_id is None:
                print("No question to answer yet.", flush=True)
                return None
            choice = parts[1].upper()
            if choice not in CHOICES:
                print("Choose A, B, C or D.", flush=True)
                return None
            data.update(answer=choice, question_id=self.question_id)
        return action, data

    def show(self, message):
        kind = message["kind"]
        data = message["data"]
        if kind == "error":
            print(f"ERROR {data['code']}: {data['message']}", flush=True)
            return
        action = message["action"]
        if kind == "event":
            self.show_event(action, data)
            return
        if action == "login":
            self.user_id = data["id"]
            print(f"Connected as {data['name']} [{data['id']}]. Type /help.", flush=True)
        elif action == "quizzes":
            print("Quizzes:", flush=True)
            for quiz in data["quizzes"]:
                print(f"  {quiz['quiz_id']} — {quiz['title']} ({quiz['count']} questions) "
                      f"{quiz['description']}", flush=True)
        elif action == "rooms":
            print("Joinable rooms:", flush=True)
            for room in data["rooms"]:
                print(f"  {room['code']} — {room['quiz_id']} ({room['players']} players)",
                      flush=True)
            if not data["rooms"]:
                print("  No rooms", flush=True)
        elif action == "players":
            show_room(data)
        elif action == "answer":
            print("Answer accepted. Waiting for the round to close.", flush=True)
        elif action == "score":
            show_standings(data["standings"], self.user_id)
        elif action == "leave":
            self.question_id = None
            print("Left room.", flush=True)
        elif action == "quit":
            print("Disconnected.", flush=True)

    def show_event(self, action, data):
        if action == "room":
            show_room(data)
        elif action == "started":
            print(f"\nQuiz started: {data['title']}", flush=True)
        elif action == "question":
            self.question_id = data["question_id"]
            self.question_number = data["number"]
            text = terminal_text(data["text"])
            print(f"\n{DIVIDER}", flush=True)
            print(f"Question {data['number']}/{data['total']} "
                  f"({data['time_limit']}s, {data['points']} points)", flush=True)
            print(f"\n{text}\n", flush=True)
            for key, value in data["options"].items():
                print(f"  {key}. {terminal_text(value)}", flush=True)
            print("\nType A, B, C or D, then press Enter.", flush=True)
        elif action == "result":
            self.question_id = None
            your_answer = data["your_answer"] or "none"
            print(f"\nResult for question {self.question_number}", flush=True)
            print(f"  Your answer: {your_answer:<4}    Correct: {data['correct_answer']}",
                  flush=True)
            print(f"  Points: {data['points_awarded']}.", flush=True)
            show_standings(data["standings"], self.user_id, "Current standings")
        elif action == "finished":
            print(f"\n{DIVIDER}\nQuiz finished.", flush=True)
            show_standings(data["standings"], self.user_id, "Final standings")

    def run(self, user_id, name):
        events = queue.Queue()
        Thread(target=read_network, args=(self.sock, events), daemon=True).start()
        self.send("login", {"id": user_id, "name": name})
        logged_in = False
        quitting = False
        while True:
            try:
                event, value = events.get(timeout=5 if quitting or not logged_in else None)
            except queue.Empty:
                print("Server did not respond.", file=sys.stderr)
                return 1
            if event == "closed":
                print("Server closed the connection.", file=sys.stderr)
                return 1
            if event == "failure":
                print(f"Connection error: {value}", file=sys.stderr)
                return 1
            if event == "message":
                self.show(value)
                if value["kind"] == "error" and not logged_in:
                    return 1
                if value["kind"] == "reply" and value["action"] == "quit":
                    return 0
                if not logged_in and value["kind"] == "reply":
                    logged_in = True
                    Thread(target=read_input, args=(events,), daemon=True).start()
                continue
            if quitting:
                continue
            if value is None:
                action, data = "quit", {}
            else:
                parsed = self.command(value)
                if parsed is None:
                    continue
                action, data = parsed
            self.send(action, data)
            quitting = action == "quit"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True)
    parser.add_argument("--port", required=True, type=port_number)
    parser.add_argument("--id", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    try:
        with socket.create_connection((args.server, args.port), timeout=5) as sock:
            sock.settimeout(5)
            return TerminalClient(sock).run(args.id, args.name)
    except KeyboardInterrupt:
        print("\nDisconnected.", flush=True)
        return 0
    except (OSError, ProtocolError, KeyError, TypeError, ValueError) as exc:
        print(f"CLIENT_ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
