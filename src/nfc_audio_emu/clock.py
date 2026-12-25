"""Virtual time shared by the emulated devices and the host-side code."""

from __future__ import annotations

from typing import Callable, List


class SimClock:
    """Monotonic virtual clock with microsecond resolution.

    Nothing here sleeps: ``advance`` just moves the time forward and lets the
    registered listeners (for example an audio pump that plays the role of a
    background task) catch up.
    """

    def __init__(self) -> None:
        self._now_us = 0
        self._listeners: List[Callable[[int], None]] = []
        self._in_tick = False

    @property
    def now_us(self) -> int:
        return self._now_us

    @property
    def now_ms(self) -> float:
        return self._now_us / 1000.0

    @property
    def now_s(self) -> float:
        return self._now_us / 1_000_000.0

    def millis(self) -> int:
        return self._now_us // 1000

    def on_advance(self, listener: Callable[[int], None]) -> None:
        """Call ``listener(now_us)`` after every time step."""
        self._listeners.append(listener)

    def advance_us(self, dt_us: int) -> None:
        if dt_us < 0:
            raise ValueError("time cannot go backwards")
        self._now_us += int(dt_us)
        if self._in_tick:  # a listener advanced the clock: do not recurse
            return
        self._in_tick = True
        try:
            for listener in self._listeners:
                listener(self._now_us)
        finally:
            self._in_tick = False

    def advance_ms(self, dt_ms: float) -> None:
        self.advance_us(int(round(dt_ms * 1000)))
