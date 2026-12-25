from __future__ import annotations

import queue
import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Any, Iterator


class EventBus:
    """进程内发布/订阅总线，供 Web SSE 实时订阅队列、日志、进度事件。"""

    def __init__(self, history_size: int = 500):
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue] = set()
        self._seq = 0
        self.log_history: deque[dict[str, Any]] = deque(maxlen=history_size)

    def publish(self, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            event = {"seq": self._seq, "type": event_type, "ts": time.time(), "data": data}
            if event_type == "log":
                self.log_history.append(event)
            dead = []
            for q in self._subscribers:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.discard(q)
        return event

    def log(self, message: str, task_id: int | None = None, level: str = "info") -> None:
        self.publish("log", {"message": message, "task_id": task_id, "level": level})

    @contextmanager
    def subscribe(self) -> Iterator[queue.Queue]:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._lock:
            self._subscribers.add(q)
        try:
            yield q
        finally:
            with self._lock:
                self._subscribers.discard(q)


bus = EventBus()
