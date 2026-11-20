import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import Client


class BlockedSocket:
    """Deterministic stand-in for a peer whose TCP receive window is full."""
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def settimeout(self, value):
        pass

    def sendall(self, data):
        self.entered.set()
        self.release.wait(2)

    def shutdown(self, how):
        self.release.set()

    def close(self):
        self.release.set()


class TransportTests(unittest.TestCase):
    def test_send_does_not_wait_for_a_slow_peer(self):
        sock = BlockedSocket()
        client = Client(sock, ("test", 0))
        completed = threading.Event()
        def send():
            client.send({"type": "event", "event": "test"})
            completed.set()
        worker = threading.Thread(target=send)
        try:
            worker.start()
            self.assertTrue(sock.entered.wait(1), "writer did not start")
            self.assertTrue(completed.wait(0.2), "server send blocked on slow peer")
        finally:
            sock.release.set()
            worker.join(2)
            if hasattr(client, "close"):
                client.close()

    def test_full_outbox_disconnects_only_slow_peer(self):
        sock = BlockedSocket()
        client = Client(sock, ("test", 0))
        try:
            client.send({"event": "first"})
            self.assertTrue(sock.entered.wait(1))
            for i in range(150):
                client.send({"event": "queued", "number": i})
            self.assertFalse(client.alive)
        finally:
            sock.release.set()
            client.close()
            client.writer.join(2)


if __name__ == "__main__":
    unittest.main()
