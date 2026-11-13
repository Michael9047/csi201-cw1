"""In-memory sessions and tournament rules, owned by the server event loop."""
from dataclasses import dataclass, field
from secrets import token_hex
from time import monotonic


class Rejected(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass
class Room:
    code: str
    quiz: dict
    host: str
    members: dict = field(default_factory=dict)
    ready: set = field(default_factory=set)
    state: str = "lobby"
    index: int = -1
    deadline: float = 0.0
    answers: dict = field(default_factory=dict)
    scores: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)

    @property
    def question(self):
        return self.quiz["questions"][self.index]

    def standings(self):
        return [
            {"id": user_id, "name": self.names[user_id], "score": self.scores[user_id]}
            for user_id in sorted(self.scores, key=lambda uid: (-self.scores[uid], uid))
        ]

    def view(self):
        return {
            "code": self.code, "quiz_id": self.quiz["quiz_id"],
            "state": self.state, "host": self.host,
            "players": [
                {"id": uid, "name": peer.name, "ready": uid in self.ready}
                for uid, peer in self.members.items()
            ],
        }


class Tournament:
    ROOM_LIMIT = 20
    MIN_PLAYERS = 2
    INTERMISSION = 1.0

    def __init__(self, bank, emit):
        self.bank = bank
        self.emit = emit
        self.rooms = {}
        self.users = {}
        self.names = set()
        self.actions = {
            "quizzes": self.quizzes, "rooms": self.list_rooms,
            "create": self.create, "join": self.join, "players": self.players,
            "ready": self.ready, "start": self.start, "answer": self.answer,
            "score": self.score, "leave": self.leave,
        }

    def dispatch(self, peer, action, data):
        if action == "login":
            return self.login(peer, data)
        if peer.user_id is None:
            raise Rejected("LOGIN_REQUIRED", "Log in first")
        if action == "quit":
            return {}
        handler = self.actions.get(action)
        if handler is None:
            raise Rejected("UNKNOWN_ACTION", "Unknown action")
        return handler(peer, data)

    def login(self, peer, data):
        if peer.user_id is not None:
            raise Rejected("ALREADY_LOGGED_IN", "Connection already logged in")
        user_id = self.identity(data.get("id"), "id", 32)
        name = self.identity(data.get("name"), "name", 64)
        if user_id in self.users:
            raise Rejected("DUPLICATE_ID", "ID already in use")
        if name.casefold() in self.names:
            raise Rejected("DUPLICATE_NAME", "Display name already in use")
        peer.user_id, peer.name = user_id, name
        self.users[user_id] = peer
        self.names.add(name.casefold())
        return {"id": user_id, "name": name}

    @staticmethod
    def identity(value, field_name, limit):
        if (not isinstance(value, str) or not 1 <= len(value) <= limit
                or not value.isprintable() or value.strip() != value):
            raise Rejected("INVALID_FIELD", f"Invalid {field_name}")
        return value

    def quizzes(self, peer, data):
        return {"quizzes": [
            {"quiz_id": quiz["quiz_id"], "title": quiz["title"],
             "description": quiz["description"], "count": len(quiz["questions"])}
            for quiz in self.bank.values()
        ]}

    def list_rooms(self, peer, data):
        return {"rooms": [
            {"code": room.code, "quiz_id": room.quiz["quiz_id"],
             "players": len(room.members), "host": room.host}
            for room in self.rooms.values()
            if room.state == "lobby" and len(room.members) < self.ROOM_LIMIT
        ]}

    def create(self, peer, data):
        self.require_no_room(peer)
        quiz_id = data.get("quiz_id")
        if not isinstance(quiz_id, str) or quiz_id not in self.bank:
            raise Rejected("QUIZ_NOT_FOUND", "Unknown quiz ID")
        code = token_hex(3).upper()
        while code in self.rooms:
            code = token_hex(3).upper()
        room = Room(code, self.bank[quiz_id], peer.user_id)
        self.rooms[code] = room
        return self.add_member(room, peer)

    def join(self, peer, data):
        self.require_no_room(peer)
        code = data.get("code")
        room = self.rooms.get(code.upper()) if isinstance(code, str) else None
        if room is None:
            raise Rejected("ROOM_NOT_FOUND", "Unknown room code")
        if room.state != "lobby":
            raise Rejected("ROOM_CLOSED", "Only lobby rooms accept players")
        if len(room.members) >= self.ROOM_LIMIT:
            raise Rejected("ROOM_FULL", "Room is full")
        return self.add_member(room, peer)

    def add_member(self, room, peer):
        room.members[peer.user_id] = peer
        peer.room = room
        return self.publish_room(room)

    @staticmethod
    def require_no_room(peer):
        if peer.room is not None:
            raise Rejected("ALREADY_IN_ROOM", "Leave your current room first")

    @staticmethod
    def require_room(peer):
        if peer.room is None:
            raise Rejected("NO_ROOM", "Join or create a room first")
        return peer.room

    def players(self, peer, data):
        return self.require_room(peer).view()

    def ready(self, peer, data):
        room = self.require_room(peer)
        if room.state != "lobby":
            raise Rejected("NOT_IN_LOBBY", "Readiness applies only in the lobby")
        ready = data.get("ready")
        if type(ready) is not bool:
            raise Rejected("INVALID_FIELD", "Expected a boolean readiness value")
        if ready:
            room.ready.add(peer.user_id)
        else:
            room.ready.discard(peer.user_id)
        return self.publish_room(room)

    def start(self, peer, data):
        room = self.require_room(peer)
        if room.state != "lobby":
            raise Rejected("NOT_IN_LOBBY", "The quiz has already started")
        if room.host != peer.user_id:
            raise Rejected("NOT_HOST", "Only the host can start")
        if len(room.members) < self.MIN_PLAYERS or room.ready != room.members.keys():
            raise Rejected("NOT_READY", "At least two players must all be ready")
        room.names = {uid: member.name for uid, member in room.members.items()}
        room.scores = dict.fromkeys(room.names, 0)
        self.broadcast(room, "started", {"code": room.code, "title": room.quiz["title"]})
        self.open_question(room)
        return {"code": room.code}

    def open_question(self, room):
        room.index += 1
        room.state = "open"
        room.answers.clear()
        question = room.question
        room.deadline = monotonic() + question["time_limit"]
        public = {key: question[key] for key in
                  ("question_id", "text", "options", "time_limit", "points")}
        self.broadcast(room, "question", {
            **public, "code": room.code, "number": room.index + 1,
            "total": len(room.quiz["questions"]),
        })

    def answer(self, peer, data):
        room = self.require_room(peer)
        uid = peer.user_id
        if room.state != "open" or monotonic() >= room.deadline:
            raise Rejected("QUESTION_CLOSED", "There is no open question")
        if data.get("question_id") != room.question["question_id"]:
            raise Rejected("QUESTION_MISMATCH", "Answer does not match the current question")
        value = data.get("answer")
        if value not in ("A", "B", "C", "D"):
            raise Rejected("INVALID_ANSWER", "Choose A, B, C or D")
        if uid in room.answers:
            raise Rejected("DUPLICATE_ANSWER", "You already answered this question")
        room.answers[uid] = value
        if room.members.keys() <= room.answers.keys():
            self.close_question(room)
        return {"question_id": data["question_id"], "accepted": True}

    def close_question(self, room):
        question = room.question
        correct = question["answer"]
        awards = {
            uid: question["points"] if value == correct else 0
            for uid, value in room.answers.items()
        }
        for uid, points in awards.items():
            room.scores[uid] += points
        standings = room.standings()
        for uid, peer in room.members.items():
            self.emit(peer, "result", {
                "code": room.code, "question_id": question["question_id"],
                "correct_answer": correct, "your_answer": room.answers.get(uid),
                "points_awarded": awards.get(uid, 0), "standings": standings,
            })
        if room.index + 1 == len(room.quiz["questions"]):
            room.state = "finished"
            self.broadcast(room, "finished", {"code": room.code, "standings": standings})
        else:
            room.state = "intermission"
            room.deadline = monotonic() + self.INTERMISSION

    def score(self, peer, data):
        room = self.require_room(peer)
        return {"standings": room.standings()}

    def leave(self, peer, data):
        self.require_room(peer)
        self.remove_member(peer)
        return {}

    def remove_member(self, peer):
        room = peer.room
        if room is None:
            return
        uid = peer.user_id
        peer.room = None
        del room.members[uid]
        room.ready.discard(uid)
        if not room.members:
            del self.rooms[room.code]
            return
        if room.host == uid:
            room.host = next(iter(room.members))
        self.publish_room(room)
        if room.state == "open" and room.members.keys() <= room.answers.keys():
            self.close_question(room)

    def disconnect(self, peer):
        self.remove_member(peer)
        if peer.user_id is not None:
            del self.users[peer.user_id]
            self.names.remove(peer.name.casefold())

    def publish_room(self, room):
        view = room.view()
        self.broadcast(room, "room", view)
        return view

    def broadcast(self, room, event, data):
        for peer in room.members.values():
            self.emit(peer, event, data)

    def tick(self):
        now = monotonic()
        for room in self.rooms.values():
            if now < room.deadline:
                continue
            if room.state == "open":
                self.close_question(room)
            elif room.state == "intermission":
                self.open_question(room)

    def wait_time(self):
        now = monotonic()
        return max(0.0, min(
            (room.deadline - now for room in self.rooms.values()
             if room.state in ("open", "intermission")),
            default=0.25,
        ))
