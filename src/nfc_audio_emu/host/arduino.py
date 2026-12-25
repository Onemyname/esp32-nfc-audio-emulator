"""A very small stand-in for the microcontroller side: time, pins, I2C, SD, NVS.

Only what a port of a sketch needs to talk to the emulated chips.  It is not
an Arduino core and it does not run C++.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional

from ..clock import SimClock

LOW, HIGH = 0, 1


class DeepSleep(Exception):
    """Raised by ``Board.deep_sleep`` to end the run, like esp_deep_sleep_start()."""


class I2cBus:
    """Transaction-level I2C master.  Each transfer costs bus time on the clock."""

    def __init__(self, clock: SimClock, frequency_hz: int = 100_000) -> None:
        self.clock = clock
        self.frequency_hz = frequency_hz
        self.devices: List[object] = []

    def attach(self, device: object) -> None:
        self.devices.append(device)

    def _spend(self, byte_count: int) -> None:
        self.clock.advance_us(int((byte_count + 1) * 9 * 1_000_000 / self.frequency_hz))

    def write(self, address: int, data: bytes) -> bool:
        acked = any(dev.i2c_write(address, bytes(data)) for dev in self.devices)
        self._spend(len(data) if acked else 0)
        return acked

    def read(self, address: int, count: int) -> Optional[bytes]:
        """Returns ``None`` when nobody acknowledged the address."""
        for dev in self.devices:
            data = dev.i2c_read(address, count)
            if data is not None:
                self._spend(count)
                return data
        self._spend(0)
        return None


class Board:
    """Pins, serial log, key-value storage, files and battery of the virtual board."""

    def __init__(self, clock: Optional[SimClock] = None) -> None:
        self.clock = clock or SimClock()
        self.i2c = I2cBus(self.clock)
        self.pins: Dict[int, int] = {}
        self.inputs: Dict[int, Callable[[], int]] = {}
        self._watchers: Dict[int, List[Callable[[int, int], None]]] = {}
        self.pin_log: List[tuple] = []          # (t_us, pin, level)
        self.serial: List[str] = []
        self.prefs: Dict[str, int] = {}
        self.files: Dict[str, bytes] = {}       # the SD card: path -> content
        self.sd_present = True
        self.battery_mv = 4000.0                # at the battery, before the divider
        self.sleep_reason: Optional[str] = None

    # time
    def millis(self) -> int:
        return self.clock.millis()

    def delay(self, ms: float) -> None:
        self.clock.advance_ms(ms)

    # pins
    def watch(self, pin: int, callback: Callable[[int, int], None]) -> None:
        """``callback(level, t_us)`` on every change of an output pin."""
        self._watchers.setdefault(pin, []).append(callback)

    def digital_write(self, pin: int, level: int) -> None:
        level = HIGH if level else LOW
        if self.pins.get(pin) == level:
            return
        self.pins[pin] = level
        self.pin_log.append((self.clock.now_us, pin, level))
        for callback in self._watchers.get(pin, []):
            callback(level, self.clock.now_us)

    def digital_read(self, pin: int) -> int:
        if pin in self.inputs:
            return HIGH if self.inputs[pin]() else LOW
        return self.pins.get(pin, HIGH)       # inputs idle high (pull-ups)

    def pin_history(self, pin: int) -> List[tuple]:
        return [(t, level) for t, p, level in self.pin_log if p == pin]

    # serial
    def println(self, text: str) -> None:
        self.serial.append(f"[{self.clock.now_ms / 1000:8.3f}] {text}")

    # SD card
    def list_dir(self, folder: str) -> Optional[List[str]]:
        prefix = folder.rstrip("/") + "/"
        names = [p[len(prefix):] for p in self.files if p.startswith(prefix) and "/" not in p[len(prefix):]]
        return names or None

    def append_line(self, path: str, line: str) -> None:
        self.files[path] = self.files.get(path, b"") + line.encode() + b"\r\n"

    # power
    def deep_sleep(self, reason: str) -> None:
        self.sleep_reason = reason
        raise DeepSleep(reason)
