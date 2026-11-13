"""Run the quiz tournament over raw, nonblocking TCP sockets."""
import argparse
from dataclasses import dataclass, field
import selectors
import socket
import sys
from time import monotonic

from protocol import Decoder, ProtocolError, VERSION, encode, port_number
from question_bank import load_bank
from tournament import Rejected, Tournament

MAX_CONNECTIONS = 64
MAX_PENDING = 512 * 1024
LOGIN_TIMEOUT = 15
CLOSE_TIMEOUT = 2


@dataclass(eq=False)
class Peer:
    sock: socket.socket
    user_id: str = None
    name: str = None
    room: object = None
    decoder: Decoder = field(default_factory=Decoder)
    pending: bytearray = field(default_factory=bytearray)
    events: list = field(default_factory=list)
    connected_at: float = field(default_factory=monotonic)
    close_at: float = None


class Server:
    def __init__(self, selector, listener, bank):
        self.selector = selector
        self.listener = listener
        self.peers = set()
        self.dropped = set()
        self.tournament = Tournament(bank, self.stage_event)

    @staticmethod
    def stage_event(peer, action, data):
        peer.events.append({"v": VERSION, "kind": "event", "action": action, "data": data})

    def run(self):
        self.selector.register(self.listener, selectors.EVENT_READ)
        print("SERVER_READY", flush=True)
        try:
            while True:
                self.tournament.tick()
                self.expire_peers()
                self.flush_events()
                for key, mask in self.selector.select(min(0.25, self.tournament.wait_time())):
                    peer = key.data
                    if peer is None:
                        self.accept()
                    elif peer in self.peers and peer not in self.dropped:
                        if mask & selectors.EVENT_READ:
                            self.read(peer)
                        if mask & selectors.EVENT_WRITE and peer not in self.dropped:
                            self.write(peer)
                    self.flush_events()
        finally:
            for peer in tuple(self.peers):
                self.close(peer)

    def accept(self):
        try:
            conn, _ = self.listener.accept()
        except BlockingIOError:
            return
        if len(self.peers) >= MAX_CONNECTIONS:
            conn.close()
            return
        conn.setblocking(False)
        peer = Peer(conn)
        self.peers.add(peer)
        self.selector.register(conn, selectors.EVENT_READ, peer)

    def read(self, peer):
        try:
            data = peer.sock.recv(8192)
            if not data:
                self.dropped.add(peer)
                return
            for request in peer.decoder.feed(data):
                self.handle(peer, request)
                self.flush_events()
                if peer.close_at is not None or peer in self.dropped or peer not in self.peers:
                    break
        except BlockingIOError:
            pass
        except ProtocolError as exc:
            self.error(peer, None, "INVALID_FRAME", str(exc))
            self.close_after_write(peer)
        except OSError:
            self.dropped.add(peer)

    def handle(self, peer, request):
        rid = request.get("rid")
        if type(rid) is not int or not 1 <= rid <= 2**31 - 1:
            self.error(peer, None, "INVALID_REQUEST", "Invalid request ID")
            return
        action = request.get("action")
        data = request.get("data")
        version = request.get("v")
        if (type(version) is not int or version != VERSION
                or request.get("kind") != "request"
                or not isinstance(action, str) or not isinstance(data, dict)):
            self.error(peer, rid, "INVALID_REQUEST", "Expected a v1 request envelope")
            return
        try:
            result = self.tournament.dispatch(peer, action, data)
        except Rejected as exc:
            self.error(peer, rid, exc.code, str(exc))
            return
        self.queue(peer, {"v": VERSION, "kind": "reply", "rid": rid,
                          "action": action, "data": result})
        if action == "quit":
            self.close_after_write(peer)

    def error(self, peer, rid, code, message):
        self.queue(peer, {"v": VERSION, "kind": "error", "rid": rid,
                          "data": {"code": code, "message": message}})

    def queue(self, peer, message):
        frame = encode(message)
        if len(peer.pending) + len(frame) > MAX_PENDING:
            self.dropped.add(peer)
            return
        peer.pending.extend(frame)
        self.update_interest(peer)

    def update_interest(self, peer):
        flags = selectors.EVENT_READ if peer.close_at is None else 0
        if peer.pending:
            flags |= selectors.EVENT_WRITE
        if flags:
            self.selector.modify(peer.sock, flags, peer)
        else:
            self.dropped.add(peer)

    def close_after_write(self, peer):
        peer.close_at = monotonic() + CLOSE_TIMEOUT
        self.update_interest(peer)

    def write(self, peer):
        if not peer.pending:
            return
        try:
            count = peer.sock.send(peer.pending)
        except BlockingIOError:
            return
        except OSError:
            count = 0
        if count:
            del peer.pending[:count]
            self.update_interest(peer)
        else:
            self.dropped.add(peer)

    def expire_peers(self):
        now = monotonic()
        for peer in self.peers:
            if peer.close_at is not None:
                if now >= peer.close_at:
                    self.dropped.add(peer)
            elif peer.user_id is None and now - peer.connected_at >= LOGIN_TIMEOUT:
                self.dropped.add(peer)

    def flush_events(self):
        while True:
            for peer in tuple(self.peers):
                if peer.close_at is None and peer not in self.dropped:
                    for event in peer.events:
                        self.queue(peer, event)
                        if peer in self.dropped:
                            break
                peer.events.clear()
            if not self.dropped:
                return
            dropped = tuple(self.dropped)
            self.dropped.clear()
            for peer in dropped:
                self.close(peer)

    def close(self, peer):
        self.tournament.disconnect(peer)
        self.peers.remove(peer)
        self.selector.unregister(peer.sock)
        peer.sock.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=port_number, required=True)
    parser.add_argument("--questions", required=True)
    args = parser.parse_args()
    try:
        bank = load_bank(args.questions)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"QUESTION_BANK_ERROR: {exc}", file=sys.stderr)
        return 2
    try:
        with socket.create_server((args.host, args.port)) as listener:
            listener.setblocking(False)
            with selectors.DefaultSelector() as selector:
                Server(selector, listener, bank).run()
    except KeyboardInterrupt:
        print("SERVER_STOPPED", flush=True)
    except OSError as exc:
        print(f"SERVER_ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
