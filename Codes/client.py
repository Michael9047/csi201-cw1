#!/usr/bin/env python3
"""Command-line TCP quiz client for CSI201 Coursework I (Python 3.12 stdlib only)."""
import argparse
import os
import queue
import socket
import sys
import threading
import uuid
from protocol import LineBuffer, ProtocolError, FrameTooLarge, decode_message, encode_message


def terminal_text(value):
    """Render untrusted text without terminal escape/control sequences."""
    return "".join(c if c.isprintable() else " " for c in str(value))


def print_table(headers, rows):
    rows = [[terminal_text(value) for value in row] for row in rows]
    widths = [max(len(str(h)), *(len(row[i]) for row in rows)) if rows else len(h)
              for i, h in enumerate(headers)]
    print("  ".join(h.ljust(w) for h, w in zip(headers, widths)))
    print("  ".join("-" * w for w in widths))
    for row in rows:
        print("  ".join(value.ljust(w) for value, w in zip(row, widths)))


def console_lines(stream):
    """Use unbuffered OS reads so an idle daemon cannot lock stdin at exit."""
    try:
        descriptor = stream.fileno()
    except (AttributeError, OSError, ValueError):
        # File-like test/embedded streams without an OS descriptor.
        while True:
            line = stream.readline()
            yield line
            if not line:
                return
    else:
        buffered = b""
        discarded = False
        encoding = getattr(stream, "encoding", None) or "utf-8"
        while True:
            chunk = os.read(descriptor, 4096)
            if not chunk:
                if buffered and not discarded:
                    yield buffered.decode(encoding, errors="replace")
                yield ""
                return
            buffered += chunk
            while b"\n" in buffered:
                raw, buffered = buffered.split(b"\n", 1)
                if discarded or len(raw) > 4096:
                    yield "__command_too_long__\n"
                else:
                    yield raw.decode(encoding, errors="replace") + "\n"
                discarded = False
            if len(buffered) > 4096:
                buffered = b""
                discarded = True

class QuizClient:
    def __init__(self, host, port, user_id, name):
        self.sock = socket.create_connection((host, port), timeout=10)
        self.sock.settimeout(1.0)
        self.send_lock = threading.Lock()
        self.pending = {}
        self.pending_lock = threading.Lock()
        self.events = queue.Queue()
        self.state_lock = threading.Lock()
        self.current_question = None  # (room_id, question_id), last displayed open question
        self.room_id = None
        self.running = True
        self.receiver_thread = threading.Thread(target=self.receiver, daemon=True)
        self.receiver_thread.start()
        try:
            self.request("HELLO", user_id=user_id, name=name)
        except Exception:
            self.close()
            raise

    def send(self, message):
        data = encode_message(message)
        with self.send_lock:
            self.sock.sendall(data)

    def request(self, op, **fields):
        rid = uuid.uuid4().hex
        waiter = queue.Queue(maxsize=1)
        with self.pending_lock:
            if not self.running:
                raise RuntimeError("Connection is closed")
            self.pending[rid] = waiter
        try:
            self.send({"request_id": rid, "op": op, **fields})
            response = waiter.get(timeout=15)
        except (OSError, queue.Empty, ValueError) as exc:
            raise RuntimeError(f"Request failed: {exc}") from exc
        finally:
            with self.pending_lock:
                self.pending.pop(rid, None)
        if not response.get("ok"):
            raise RuntimeError(response.get("error", "Server rejected request"))
        return response

    def receiver(self):
        frames = LineBuffer()
        try:
            while self.running:
                try:
                    chunk = self.sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                for raw in frames.feed(chunk):
                    try:
                        msg = decode_message(raw)
                    except ProtocolError:
                        self.events.put({"event": "network_error", "message": "Malformed server message"})
                        continue
                    if msg.get("type") == "response":
                        with self.pending_lock:
                            waiter = self.pending.get(str(msg.get("request_id")))
                        if waiter:
                            try:
                                waiter.put_nowait(msg)
                            except queue.Full:
                                pass
                    elif msg.get("type") == "event":
                        self.events.put(msg)
                    else:
                        self.events.put({"event": "network_error", "message": msg.get("error", "Unknown server error")})
        except (OSError, FrameTooLarge):
            pass
        finally:
            self.running = False
            with self.pending_lock:
                for waiter in self.pending.values():
                    try:
                        waiter.put_nowait({"ok": False, "error": "Connection closed"})
                    except queue.Full:
                        pass
            self.events.put({"event": "connection_closed"})

    def show_events(self):
        shown = False
        while True:
            try:
                e = self.events.get_nowait()
            except queue.Empty:
                break
            with self.state_lock:
                if "room_id" in e and e["room_id"] != self.room_id:
                    continue  # Ignore queued events from a room already left.
            shown = True
            kind = e.get("event")
            if kind == "question":
                q = e["question"]
                with self.state_lock:
                    self.room_id = e["room_id"]
                    self.current_question = (e["room_id"], q["question_id"])
                print(f"\n{'=' * 60}")
                print(f"ROOM {terminal_text(e['room_id'])} | QUESTION {e['number']}/{e['total']} | {terminal_text(q['question_id'])}")
                print(terminal_text(q["text"]))
                for key in "ABCD":
                    print(f"  {key}. {terminal_text(q['options'][key])}")
                print(f"Limit: {q['time_limit']} seconds (server clock) | Points: {q['points']}")
                print(f"Answer once: answer B   | Explicit question: answer {terminal_text(q['question_id'])} B")
                print("=" * 60)
            elif kind == "question_result":
                with self.state_lock:
                    if self.current_question == (e["room_id"], e["question_id"]):
                        self.current_question = None
                print(f"\n[RESULT {terminal_text(e['question_id'])}] Correct answer: {terminal_text(e['correct_answer'])}")
                print_table(["PLAYER", "ID", "ANSWER", "RESULT", "TOTAL"],
                            [[r["name"], r["user_id"], r["answer"] or "-",
                              "correct" if r["correct"] else "zero", r["score"]] for r in e["results"]])
            elif kind == "leaderboard":
                print("\n=== FINAL LEADERBOARD ===")
                print_table(["RANK", "PLAYER", "ID", "POINTS"],
                            [[i, r["name"], r["user_id"], r["score"]]
                             for i, r in enumerate(e["leaderboard"], 1)])
            elif kind == "game_started":
                print("\n[EVENT] Tournament started")
            elif kind == "participant_joined":
                print(f"\n[ROOM] {terminal_text(e['user_id'])} joined")
            elif kind == "participant_left":
                print(f"\n[ROOM] {terminal_text(e['user_id'])} left")
            elif kind == "host_changed":
                print(f"\n[ROOM] New host: {terminal_text(e['host'])}")
            elif kind == "ready_changed":
                print(f"\n[ROOM] {terminal_text(e['user_id'])} is ready")
            elif kind == "game_finished":
                print("\n[EVENT] Tournament finished")
                with self.state_lock:
                    self.current_question = None
            elif kind == "network_error":
                print(f"\n[NETWORK] {terminal_text(e['message'])}")
            elif kind == "connection_closed":
                print("\n[NETWORK] Connection closed")
        return shown

    def command(self, line, question_context=None, captured=False):
        parts = line.strip().split()
        if not parts:
            return True
        cmd, args = parts[0].lower(), parts[1:]
        if cmd == "__command_too_long__":
            raise RuntimeError("Command exceeds the 4096-byte input limit")
        elif cmd == "help" and not args:
            print("""Commands:
  quizzes                  list available quizzes
  create <quiz_id>         create a room (you become host)
  rooms                    list joinable rooms
  join <room_id>           join a waiting room
  players                  show room participants and readiness
  ready                    mark yourself ready
  start                    host starts after everyone is ready (minimum 2 players)
  answer <A|B|C|D>         answer the displayed question once
  answer <question_id> B   explicitly identify the displayed question
  status                   show local room/question state
  leave                    leave your room
  help                     show this help
  quit                     disconnect""")
        elif cmd == "quizzes" and not args:
            for q in self.request("LIST_QUIZZES")["quizzes"]:
                print(f"{terminal_text(q['quiz_id'])}: {terminal_text(q['title'])} - {terminal_text(q['description'])} "
                      f"({q['question_count']} questions)")
        elif cmd == "create" and len(args) == 1:
            r = self.request("CREATE_ROOM", quiz_id=args[0])
            with self.state_lock:
                self.room_id, self.current_question = r["room_id"], None
            print("[ROOM] Created", r["room_id"], "| You are host. Ask players to join, then all type ready.")
        elif cmd == "rooms" and not args:
            rooms = self.request("LIST_ROOMS")["rooms"]
            if not rooms:
                print("No joinable rooms.")
            else:
                print_table(["ROOM", "QUIZ", "HOST", "PLAYERS"],
                            [[r['room_id'], r['quiz_id'], r['host'], r['players']] for r in rooms])
        elif cmd == "join" and len(args) == 1:
            r = self.request("JOIN_ROOM", room_id=args[0])
            with self.state_lock:
                self.room_id, self.current_question = r["room_id"], None
            print("[ROOM] Joined", r["room_id"], "| Type players to inspect, then ready.")
        elif cmd == "players" and not args:
            r = self.request("PARTICIPANTS")
            print_table(["ID", "NAME", "ROLE", "READY", "POINTS"],
                        [[p["user_id"], p["name"], "host" if p["user_id"] == r["host"] else "player",
                          "yes" if p["ready"] else "no", p["score"]] for p in r["participants"]])
        elif cmd == "ready" and not args:
            print(self.request("READY")["message"])
        elif cmd == "start" and not args:
            print(self.request("START")["message"])
        elif cmd == "answer" and len(args) in (1, 2):
            with self.state_lock:
                context = question_context if captured else self.current_question
            if not context:
                raise RuntimeError("No displayed open question. Wait for a question event.")
            room_id, question_id = context
            if len(args) == 2 and args[0] != question_id:
                raise RuntimeError("Question ID does not match the displayed question")
            answer = args[-1].upper()
            if answer not in "ABCD" or len(answer) != 1:
                raise RuntimeError("Use answer A, B, C or D")
            print("[ANSWER]", self.request("ANSWER", room_id=room_id,
                                           question_id=question_id, answer=answer)["message"])
        elif cmd == "status" and not args:
            with self.state_lock:
                print("[STATUS] Room:", self.room_id or "none", "| Open question:",
                      self.current_question[1] if self.current_question else "none")
        elif cmd == "leave" and not args:
            print(self.request("LEAVE")["message"])
            with self.state_lock:
                self.room_id = self.current_question = None
        elif cmd == "quit" and not args:
            try:
                print(self.request("QUIT")["message"])
            except RuntimeError:
                pass
            return False
        else:
            print("Invalid command or arguments. Type help.")
        return True

    def run_console(self, input_stream=None):
        """One output loop renders events while a daemon waits for stdin."""
        input_stream = sys.stdin if input_stream is None else input_stream
        lines = queue.Queue(maxsize=16)
        def read_lines():
            try:
                for line in console_lines(input_stream):
                    if not self.running:
                        return
                    with self.state_lock:
                        context = self.current_question
                    while self.running:
                        try:
                            lines.put((line, context), timeout=.1)
                            break
                        except queue.Full:
                            continue
                    if not line:
                        return
            except (OSError, ValueError):
                while self.running:
                    try:
                        lines.put(("", None), timeout=.1)
                        return
                    except queue.Full:
                        continue
        reader = threading.Thread(target=read_lines, daemon=True)
        reader.start()
        print("\nQUIZ TOURNAMENT | Type help for commands. Events appear automatically.", flush=True)
        print("> ", end="", flush=True)
        try:
            while self.running:
                if self.show_events():
                    print("> ", end="", flush=True)
                try:
                    line, context = lines.get(timeout=.05)
                except queue.Empty:
                    continue
                if not line:
                    break
                try:
                    if not self.command(line, context, captured=True):
                        break
                except RuntimeError as exc:
                    print("[ERROR]", terminal_text(exc))
                print("> ", end="", flush=True)
        except KeyboardInterrupt:
            print("\n[EXIT] Disconnecting...", flush=True)
        finally:
            self.show_events()

    def close(self):
        self.running = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        if threading.current_thread() is not self.receiver_thread:
            self.receiver_thread.join(1.5)

def main():
    parser = argparse.ArgumentParser(description="Networked Quiz Tournament client")
    parser.add_argument("--server", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--id", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    client = None
    try:
        client = QuizClient(args.server, args.port, args.id, args.name)
        print("Connected. Type 'help' to see commands.")
        client.run_console()
    except (OSError, RuntimeError, ValueError) as exc:
        print("Connection error:", terminal_text(exc), file=sys.stderr)
        raise SystemExit(1)
    except KeyboardInterrupt:
        print("\n[EXIT] Disconnecting...")
    finally:
        if client:
            client.close()

if __name__ == "__main__":
    main()
