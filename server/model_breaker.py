"""Skips a model that keeps failing: after MAX_FAILURES failed or timed-out calls in a row it is left out for PAUSE_S,
and the backup model is used; then it gets one call again. Every switch is logged."""
from __future__ import annotations

import threading
import time

MAX_FAILURES = 3
PAUSE_S = 300


class Breaker:
    def __init__(self, name: str):
        self.name = name
        self._lock = threading.Lock()
        self._failures = 0
        self._until = 0.0

    def choose(self, model: str, backup: str) -> str:
        """The model to call now."""
        with self._lock:
            if self._until and time.monotonic() >= self._until:
                self._until = 0.0
                self._failures = MAX_FAILURES - 1   # one more failure pauses it again
                print(f"{self.name}: trying {model} again")
            return backup if self._until else model

    def record(self, model: str, chosen: str, ok: bool) -> None:
        """The outcome of a call to `chosen`; only calls to `model` count."""
        if chosen != model:
            return
        with self._lock:
            if ok:
                self._failures = 0
                return
            self._failures += 1
            if self._failures >= MAX_FAILURES and not self._until:
                self._until = time.monotonic() + PAUSE_S
                print(f"WARNING: {self.name}: {model} failed {self._failures} times in a row, using the backup model for {PAUSE_S // 60} min")

    def reset(self) -> None:
        with self._lock:
            self._failures, self._until = 0, 0.0
