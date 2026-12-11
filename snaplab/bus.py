"""In-process event bus. The web server streams these events to phones over Server-Sent Events."""
from __future__ import annotations

from collections import deque
import queue
import secrets
import threading


CLOSED = {"type": "_closed"}          # put into a subscriber's queue when it was dropped for falling behind


class Bus:
    def __init__(self, max_queue: int = 2000, history_size: int = 500):
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self.max_queue = max_queue
        self.seq = 0
        self.boot = secrets.token_hex(6)
        self._history: deque[dict] = deque(maxlen=history_size)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self.max_queue)
        with self._lock:
            self._subs.add(q)
        return q

    def subscribe_since(self, boot: str | None, since: int | None) -> tuple[queue.Queue, list[dict], bool, int]:
        """Subscribe and return (queue, missed_events, synced, current_seq).
        If `boot` matches this server process and `since` is still covered by the replay buffer,
        `synced` is True and `missed_events` holds every event with seq > since (no full bootstrap needed)."""
        q: queue.Queue = queue.Queue(maxsize=self.max_queue)
        with self._lock:
            self._subs.add(q)
            cur = self.seq
            if boot and boot == self.boot and since is not None and 0 <= since <= cur:
                if since == cur:
                    return q, [], True, cur
                if self._history and self._history[0]["seq"] <= since + 1:
                    missed = [ev for ev in self._history if ev["seq"] > since]
                    return q, missed, True, cur
            return q, [], False, cur

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, kind: str, data: dict) -> None:
        with self._lock:
            self.seq += 1
            ev = {"type": kind, "seq": self.seq, **data}
            self._history.append(ev)
            dead = []
            for q in self._subs:
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    dead.append(q)      # a stuck client: drop it, the browser reconnects and reloads state
            for q in dead:
                self._subs.discard(q)
                # Tell the stream to end, so the browser reconnects and reloads (2026-12-01: the stream stayed open
                # with pings only, and the phone got no events for up to 15 minutes).
                while True:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        break
                try:
                    q.put_nowait(CLOSED)
                except queue.Full:
                    pass

    @property
    def listeners(self) -> int:
        with self._lock:
            return len(self._subs)
