"""Thread-safe bounded sample buffer between a sensor's capture thread and the analysis loop."""
from __future__ import annotations

import threading
import time

import numpy as np


class LiveSampleBuffer:
    """The capture side calls `push` (or `fail`); the analysis side blocks in `take` for a bounded time.

    When the analysis falls behind, the OLDEST samples are dropped, so results always describe the present.
    """

    def __init__(self, max_samples: int) -> None:
        self._max = max_samples
        self._parts: list[np.ndarray] = []
        self._size = 0
        self._error: str | None = None
        self._cond = threading.Condition()

    def push(self, samples: np.ndarray) -> None:
        with self._cond:
            self._parts.append(samples)
            self._size += len(samples)
            while self._size > self._max and len(self._parts) > 1:
                self._size -= len(self._parts.pop(0))
            self._cond.notify_all()

    def fail(self, message: str) -> None:
        with self._cond:
            self._error = message
            self._cond.notify_all()

    def take(self, count: int, timeout: float) -> np.ndarray:
        """Exactly `count` samples. Raises ConnectionError if the sensor failed or delivered too little in time."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._size < count:
                if self._error is not None:
                    raise ConnectionError(self._error)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ConnectionError("The sensor stopped sending data")
                self._cond.wait(remaining)
            data = np.concatenate(self._parts)
            rest = data[count:]
            self._parts = [rest] if len(rest) else []
            self._size = len(rest)
            return data[:count]
