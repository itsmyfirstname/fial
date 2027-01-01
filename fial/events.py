"""Per-namespace change events: the in-daemon broker and its wire format.

A namespace is always the top-level directory of a path: `/fial/index.md`
belongs to `fial`. Files at the root, such as `/LEGEND.md`, belong to the root
namespace `/`. Each namespace is a topic with its own sequence numbers and a
bounded buffer of recent events, so a subscriber that reconnects with the id of
the last event it saw gets what it missed, or a `resync` event when the buffer
no longer covers the gap.

Only changes made through this daemon are published. Edits made directly in
the storage backend are invisible by design.

Event ids have the form `<epoch>-<seq>`. The epoch changes every time the
broker is created, so a subscriber that reconnects after a daemon restart gets
`resync` rather than a replay of unrelated events.
"""

from __future__ import annotations

import json
import secrets
import socket
import threading
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from .errors import InvalidPathError
from .protocol import normalize_path
from .types import JsonObject

type EventOp = Literal["ready", "write", "delete", "resync"]

ROOT_NAMESPACE = "/"
DEFAULT_BUFFER_SIZE = 1024


def namespace_of(path: str) -> str:
    """Return the namespace of a normalized path: its first segment, or `/` at the root.

    A single-segment path such as `/LEGEND.md` names something at the root, so
    it belongs to the root namespace. `Broker.publish` also tells that
    segment's own topic when the change is a delete, since `/fial` may be the
    namespace directory itself.

    Examples:
        "/fial/decisions/0001.md" -> "fial"
        "/LEGEND.md"              -> "/"
        "/"                       -> "/"
    """
    parts = [p for p in path.split("/") if p]
    return parts[0] if len(parts) >= 2 else ROOT_NAMESPACE


def parse_namespace(raw: str) -> str:
    """Parse a namespace given as `fial`, `/fial`, `fial:///fial/` or `/` for the root.

    A namespace is a single top-level segment, so deeper paths are rejected.
    """
    text = raw.strip()
    if text in ("", ROOT_NAMESPACE, "fial:///", "fial://"):
        return ROOT_NAMESPACE
    if "://" not in text and not text.startswith("/"):
        text = "/" + text
    parts = [p for p in normalize_path(text).split("/") if p]
    if len(parts) != 1:
        raise InvalidPathError(
            f"A namespace is one top-level directory (e.g. 'fial'), not {raw!r}",
            path=raw,
        )
    return parts[0]


@dataclass(frozen=True)
class ChangeEvent:
    """One event on a namespace's stream."""

    id: str
    op: EventOp
    namespace: str
    path: str = ""
    ts: float = 0.0
    origin: str = ""

    def to_json(self) -> JsonObject:
        return {
            "id": self.id,
            "op": self.op,
            "namespace": self.namespace,
            "path": self.path,
            "ts": self.ts,
            "origin": self.origin,
        }

    @classmethod
    def from_json(cls, raw: JsonObject) -> ChangeEvent:
        op = raw.get("op")
        if op not in ("ready", "write", "delete", "resync"):
            raise ValueError(f"Unknown event op: {op!r}")
        ts = raw.get("ts", 0.0)
        return cls(
            id=str(raw.get("id", "")),
            op=op,
            namespace=str(raw.get("namespace", "")),
            path=str(raw.get("path", "")),
            ts=float(ts) if isinstance(ts, (int, float)) else 0.0,
            origin=str(raw.get("origin", "")),
        )


class _Topic:
    def __init__(self, size: int) -> None:
        self.seq = 0
        self.buffer: deque[ChangeEvent] = deque(maxlen=size)


@dataclass(frozen=True)
class Batch:
    """What a subscriber gets from one wait: new events, or an instruction to resync."""

    events: list[ChangeEvent]
    resync: bool = False
    last_seq: int = 0


class Broker:
    """Thread-safe publish/subscribe hub with one topic per top-level namespace."""

    def __init__(
        self,
        *,
        buffer_size: int = DEFAULT_BUFFER_SIZE,
        origin: str | None = None,
    ) -> None:
        if buffer_size < 1:
            raise ValueError("buffer_size must be at least 1")
        self.epoch = secrets.token_hex(4)
        self.origin = origin or socket.gethostname()
        self._buffer_size = buffer_size
        self._topics: dict[str, _Topic] = {}
        self._cond = threading.Condition()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def _topic(self, namespace: str) -> _Topic:
        topic = self._topics.get(namespace)
        if topic is None:
            topic = _Topic(self._buffer_size)
            self._topics[namespace] = topic
        return topic

    def publish(self, op: Literal["write", "delete"], path: str) -> list[ChangeEvent]:
        """Publish a change to `path` on its namespace and return the events created.

        Deleting `/` removes every namespace, so it is published on every topic
        that exists. Deleting a single-segment path such as `/fial` is also
        published on that segment's topic, if anyone has subscribed to it.
        """
        now = time.time()
        published: list[ChangeEvent] = []
        with self._cond:
            if self._closed:
                return published
            namespaces = [namespace_of(path)]
            parts = [p for p in path.split("/") if p]
            if op == "delete" and not parts:
                namespaces = sorted({ROOT_NAMESPACE, *self._topics})
            elif op == "delete" and len(parts) == 1 and parts[0] in self._topics:
                namespaces.append(parts[0])
            for ns in namespaces:
                topic = self._topic(ns)
                topic.seq += 1
                event = ChangeEvent(
                    id=f"{self.epoch}-{topic.seq}",
                    op=op,
                    namespace=ns,
                    path=path,
                    ts=now,
                    origin=self.origin,
                )
                topic.buffer.append(event)
                published.append(event)
            self._cond.notify_all()
        return published

    def current_seq(self, namespace: str) -> int:
        """Return the sequence number of the newest event on `namespace` (0 if none)."""
        with self._cond:
            return self._topic(namespace).seq

    def resolve_last_id(self, namespace: str, last_event_id: str | None) -> tuple[int, bool]:
        """Turn a client's `Last-Event-ID` into a starting sequence number.

        Returns `(after_seq, resync)`. With no id, the subscriber starts at the
        newest event and gets only what comes next. An id from another epoch,
        or from the future, means the subscriber must resync.
        """
        current = self.current_seq(namespace)
        if not last_event_id:
            return current, False
        epoch, sep, raw_seq = last_event_id.rpartition("-")
        if not sep or epoch != self.epoch or not raw_seq.isdigit():
            return current, True
        seq = int(raw_seq)
        if seq > current:
            return current, True
        return seq, False

    def wait(self, namespace: str, after_seq: int, timeout: float | None = None) -> Batch:
        """Block until `namespace` has events newer than `after_seq`, or `timeout` passes.

        Returns an empty batch on timeout or when the broker closes. Returns a
        resync batch when events after `after_seq` have already been dropped
        from the buffer.
        """
        with self._cond:
            topic = self._topic(namespace)
            self._cond.wait_for(lambda: self._closed or topic.seq > after_seq, timeout)
            if self._closed or topic.seq <= after_seq:
                return Batch(events=[], last_seq=after_seq)
            oldest = topic.buffer[0] if topic.buffer else None
            oldest_seq = int(oldest.id.rpartition("-")[2]) if oldest else topic.seq + 1
            if oldest_seq > after_seq + 1:
                return Batch(events=[], resync=True, last_seq=topic.seq)
            events = [e for e in topic.buffer if int(e.id.rpartition("-")[2]) > after_seq]
            return Batch(events=events, last_seq=topic.seq)

    def close(self) -> None:
        """Wake every waiting subscriber so its stream can end."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()


# ---------------------------------------------------------------------------
# Server-Sent Events wire format
# ---------------------------------------------------------------------------


def encode_sse(event: ChangeEvent) -> bytes:
    """Encode one event as a Server-Sent Events frame."""
    data = json.dumps(event.to_json(), separators=(",", ":"))
    return f"id: {event.id}\nevent: {event.op}\ndata: {data}\n\n".encode()


SSE_KEEPALIVE = b": keepalive\n\n"


def decode_sse(lines: Iterator[bytes]) -> Iterator[ChangeEvent]:
    """Decode a stream of Server-Sent Events lines into `ChangeEvent`s.

    Comment lines (keepalives) and fields other than `data` are skipped; the
    event's JSON payload carries everything, including its id and op.
    """
    data_lines: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line == "":
            if data_lines:
                payload = json.loads("\n".join(data_lines))
                data_lines = []
                if isinstance(payload, dict):
                    yield ChangeEvent.from_json(payload)
            continue
        if line.startswith(":"):
            continue
        field_name, _, value = line.partition(":")
        if field_name == "data":
            data_lines.append(value[1:] if value.startswith(" ") else value)
