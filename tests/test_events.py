"""Per-namespace change events: broker unit tests and end-to-end stream tests."""

from __future__ import annotations

import queue
import tempfile
import threading
import unittest
from pathlib import Path

from fial import (
    Broker,
    ChangeEvent,
    FialClient,
    FialServer,
    InvalidPathError,
    MemoryProvider,
    namespace_of,
    parse_namespace,
)
from fial.cli import parse_command
from fial.cli_args import WatchArgs
from fial.errors import CLIValidationError
from fial.events import decode_sse, encode_sse

WAIT = 5.0


class TestNamespaces(unittest.TestCase):
    def test_namespace_of(self) -> None:
        self.assertEqual(namespace_of("/fial/decisions/0001.md"), "fial")
        self.assertEqual(namespace_of("/daily-herd/index.md"), "daily-herd")
        self.assertEqual(namespace_of("/LEGEND.md"), "/")
        self.assertEqual(namespace_of("/"), "/")

    def test_parse_namespace_accepts_every_spelling(self) -> None:
        for raw in ("fial", "/fial", "/fial/", "fial:///fial", "fial:///fial/"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_namespace(raw), "fial")
        for raw in ("/", "", "fial:///"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_namespace(raw), "/")

    def test_parse_namespace_rejects_deeper_paths_and_traversal(self) -> None:
        for raw in ("fial/decisions", "/fial/features/", "../etc"):
            with self.subTest(raw=raw):
                with self.assertRaises(InvalidPathError):
                    parse_namespace(raw)


class TestBroker(unittest.TestCase):
    def test_publish_goes_only_to_its_namespace(self) -> None:
        broker = Broker(origin="test")
        broker.publish("write", "/fial/index.md")
        broker.publish("write", "/def/notes.md")

        batch = broker.wait("fial", 0, timeout=0)
        self.assertEqual([e.path for e in batch.events], ["/fial/index.md"])
        self.assertEqual(batch.events[0].origin, "test")
        self.assertEqual(batch.events[0].namespace, "fial")
        self.assertEqual(broker.wait("daily-herd", 0, timeout=0).events, [])

    def test_sequence_numbers_are_per_namespace(self) -> None:
        broker = Broker()
        a = broker.publish("write", "/fial/a.md")[0]
        broker.publish("write", "/def/b.md")
        c = broker.publish("delete", "/fial/a.md")[0]
        self.assertEqual(a.id, f"{broker.epoch}-1")
        self.assertEqual(c.id, f"{broker.epoch}-2")
        self.assertEqual(c.op, "delete")

    def test_wait_blocks_until_publish(self) -> None:
        broker = Broker()
        got: queue.Queue[list[ChangeEvent]] = queue.Queue()
        t = threading.Thread(target=lambda: got.put(broker.wait("fial", 0, timeout=WAIT).events))
        t.start()
        broker.publish("write", "/fial/x.md")
        events = got.get(timeout=WAIT)
        t.join()
        self.assertEqual([e.path for e in events], ["/fial/x.md"])

    def test_wait_times_out_empty(self) -> None:
        self.assertEqual(Broker().wait("fial", 0, timeout=0.01).events, [])

    def test_overflow_asks_for_resync(self) -> None:
        broker = Broker(buffer_size=2)
        for i in range(5):
            broker.publish("write", f"/fial/{i}.md")
        batch = broker.wait("fial", 1, timeout=0)
        self.assertTrue(batch.resync)
        self.assertEqual(batch.last_seq, 5)
        # A subscriber still inside the buffer gets a normal replay.
        replay = broker.wait("fial", 3, timeout=0)
        self.assertEqual([e.path for e in replay.events], ["/fial/3.md", "/fial/4.md"])

    def test_resolve_last_id(self) -> None:
        broker = Broker()
        broker.publish("write", "/fial/a.md")
        broker.publish("write", "/fial/b.md")
        self.assertEqual(broker.resolve_last_id("fial", None), (2, False))
        self.assertEqual(broker.resolve_last_id("fial", f"{broker.epoch}-1"), (1, False))
        self.assertEqual(broker.resolve_last_id("fial", "otherepoch-1"), (2, True))
        self.assertEqual(broker.resolve_last_id("fial", f"{broker.epoch}-99"), (2, True))
        self.assertEqual(broker.resolve_last_id("fial", "garbage"), (2, True))

    def test_deleting_a_namespace_dir_reaches_its_subscribers(self) -> None:
        broker = Broker()
        broker.current_seq("fial")  # a subscriber exists
        events = broker.publish("delete", "/fial")
        self.assertEqual(sorted(e.namespace for e in events), ["/", "fial"])
        # Writing a root file with the same name is a root change only.
        self.assertEqual([e.namespace for e in broker.publish("write", "/fial")], ["/"])

    def test_deleting_root_reaches_every_namespace(self) -> None:
        broker = Broker()
        broker.publish("write", "/fial/a.md")
        broker.publish("write", "/def/b.md")
        events = broker.publish("delete", "/")
        self.assertEqual(sorted(e.namespace for e in events), ["/", "def", "fial"])

    def test_close_wakes_waiters_and_stops_publishing(self) -> None:
        broker = Broker()
        got: queue.Queue[bool] = queue.Queue()
        t = threading.Thread(
            target=lambda: got.put(broker.wait("fial", 0, timeout=WAIT).events == [])
        )
        t.start()
        broker.close()
        self.assertTrue(got.get(timeout=WAIT))
        t.join()
        self.assertEqual(broker.publish("write", "/fial/a.md"), [])


class TestSSEFormat(unittest.TestCase):
    def test_roundtrip_skips_keepalives(self) -> None:
        event = ChangeEvent(id="e-1", op="write", namespace="fial", path="/fial/a.md", ts=1.5)
        stream = encode_sse(event) + b": keepalive\n\n" + encode_sse(event)
        lines = iter(stream.splitlines(keepends=True))
        self.assertEqual(list(decode_sse(lines)), [event, event])


class TestEventStream(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.server = FialServer(
            MemoryProvider(),
            listen=f"unix://{Path(self._tmp.name) / 'fial.sock'}",
            quiet=True,
            keepalive=0.1,
        )
        self.client = FialClient(self.server.start())

    def tearDown(self) -> None:
        self.server.close()
        self._tmp.cleanup()

    def _watch(self, namespace: str, **kwargs: str) -> queue.Queue[ChangeEvent]:
        """Start watching in a thread; return once the stream is ready.

        Any `resync` events sent before `ready` are kept in `self.preamble`.
        """
        events: queue.Queue[ChangeEvent] = queue.Queue()
        watcher = FialClient(self.client.endpoint)

        def run() -> None:
            try:
                for event in watcher.watch(namespace, idle_timeout=WAIT, **kwargs):
                    events.put(event)
            except OSError:
                pass

        self.watch_thread = threading.Thread(target=run, daemon=True)
        self.watch_thread.start()
        self.preamble: list[ChangeEvent] = []
        first = events.get(timeout=WAIT)
        while first.op == "resync":
            self.preamble.append(first)
            first = events.get(timeout=WAIT)
        self.assertEqual(first.op, "ready")
        return events

    def _next_change(self, events: queue.Queue[ChangeEvent]) -> ChangeEvent:
        return events.get(timeout=WAIT)

    def test_writes_and_deletes_reach_only_their_namespace(self) -> None:
        fial = self._watch("fial")
        herd = self._watch("fial:///daily-herd/")

        self.client.write("/fial/index.md", "hello")
        self.client.write("/daily-herd/notes.md", "moo")
        self.client.delete("/fial/index.md")

        w = self._next_change(fial)
        self.assertEqual((w.op, w.path, w.namespace), ("write", "/fial/index.md", "fial"))
        self.assertEqual(self._next_change(fial).op, "delete")
        self.assertEqual(self._next_change(herd).path, "/daily-herd/notes.md")
        self.assertTrue(herd.empty())

    def test_root_namespace_and_missed_deletes(self) -> None:
        root = self._watch("/")
        self.assertFalse(self.client.delete("/nothing-here.md"))  # nothing removed, no event
        self.client.write("/LEGEND.md", "legend")
        self.assertEqual(self._next_change(root).path, "/LEGEND.md")

    def test_resume_replays_missed_events(self) -> None:
        self.client.write("/fial/a.md", "a")
        last_seen = f"{self.server.broker.epoch}-1"
        self.client.write("/fial/b.md", "b")
        self.client.write("/fial/c.md", "c")

        events = self._watch("fial", last_event_id=last_seen)
        replayed = [events.get(timeout=WAIT).path for _ in range(2)]
        self.assertEqual(replayed, ["/fial/b.md", "/fial/c.md"])
        self.assertEqual(self.preamble, [])

    def test_stale_event_id_gets_resync(self) -> None:
        events = self._watch("fial", last_event_id="deadbeef-3")
        self.assertEqual([e.op for e in self.preamble], ["resync"])
        # After a resync the stream carries on normally.
        self.client.write("/fial/a.md", "a")
        self.assertEqual(events.get(timeout=WAIT).path, "/fial/a.md")

    def test_bad_namespace_is_http_400(self) -> None:
        conn, _ = self.client._open_connection()
        try:
            conn.request("GET", "/events?ns=fial/deeper")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 400)
            self.assertIn(b"top-level", resp.read())
        finally:
            conn.close()

    def test_close_ends_open_streams(self) -> None:
        self._watch("fial")
        self.server.close()
        self.watch_thread.join(timeout=WAIT)
        self.assertFalse(self.watch_thread.is_alive(), "stream stayed open after close()")


class TestWatchArgs(unittest.TestCase):
    def test_parses_namespace_and_last_event_id(self) -> None:
        cmd = parse_command(["watch", "fial:///fial/", "--last-event-id", "abc-3"])
        self.assertEqual(cmd, WatchArgs(namespace="fial", last_event_id="abc-3"))
        self.assertEqual(parse_command(["watch", "/"]), WatchArgs(namespace="/"))

    def test_rejects_deeper_paths(self) -> None:
        with self.assertRaisesRegex(CLIValidationError, "top-level"):
            parse_command(["watch", "fial/decisions"])


if __name__ == "__main__":
    unittest.main()
