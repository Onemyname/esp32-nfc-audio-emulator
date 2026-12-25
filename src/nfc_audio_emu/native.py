"""Runs firmware built for the host (see ``native/build.py``) against the chip models.

The shared library holds the real C++ of a sketch and its libraries.  Its I2C
transfers go to the PN532 model, the frames it writes to the I2S driver go to
the PCM5102A model, and time is the virtual clock.

A sketch keeps its state in globals, so one process can run one firmware
instance only: start every scenario in a fresh process.
"""

from __future__ import annotations

import atexit
import ctypes
import os
import struct
from typing import Callable, Dict, List, Optional, Tuple, Union

from .clock import SimClock

EMU_OK, EMU_DEEP_SLEEP, EMU_STOPPED = 0, 1, 2

_ADVANCE = ctypes.CFUNCTYPE(None, ctypes.c_uint32)
_I2C_WRITE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint8, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32)
_I2C_READ = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint8, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32)
_GPIO_WRITE = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_int)
_GPIO_READ = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)
_ANALOG = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)
_SERIAL = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32)
_I2S_WRITE = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_int32), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)
_I2S_STATE = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32)
_EVENT = ctypes.CFUNCTYPE(None, ctypes.c_char_p, ctypes.c_int64)


class _Callbacks(ctypes.Structure):
    _fields_ = [("advance_us", _ADVANCE), ("i2c_write", _I2C_WRITE), ("i2c_read", _I2C_READ),
                ("gpio_write", _GPIO_WRITE), ("gpio_read", _GPIO_READ), ("analog_millivolts", _ANALOG),
                ("serial_write", _SERIAL), ("i2s_write", _I2S_WRITE), ("i2s_state", _I2S_STATE), ("event", _EVENT)]


_loaded = False


class NativeFirmware:
    """One firmware instance with its board: pins, serial port, I2C bus, I2S output."""

    def __init__(self, library: Union[str, os.PathLike], sd_root: Union[str, os.PathLike, None] = None, *,
                 clock: Optional[SimClock] = None, dac=None, keep_frames: bool = True) -> None:
        global _loaded
        if _loaded:
            raise RuntimeError("a firmware instance already runs in this process; start a new process")
        _loaded = True
        self.clock = clock or SimClock()
        self.i2c_devices: List[object] = []
        self.pins: Dict[int, int] = {}
        self.inputs: Dict[int, Union[int, Callable[[], int]]] = {}      # level seen by digitalRead, default high
        self.analog_mv: Dict[int, Union[int, Callable[[], int]]] = {}   # millivolts at an ADC pin, default 2050
        self.pin_log: List[Tuple[int, int, int]] = []                   # (t_us, pin, level)
        self.pin_modes: Dict[int, int] = {}
        self.events: List[Tuple[int, str, int]] = []                    # (t_us, name, value)
        self._watchers: Dict[int, List[Callable[[int, int], None]]] = {}
        self._serial = bytearray()
        self.serial_times: List[Tuple[int, int]] = []                   # (t_us, offset in the serial text)
        # I2S
        self.dac = dac
        self.keep_frames = keep_frames
        self.i2s_enabled = False
        self.i2s_sample_rate = 0
        self.i2s_slot_bits = 32
        self.i2s_frames = 0                 # frames of the firmware that left the transmitter
        self.i2s_gap_frames = 0             # zero frames sent while the firmware supplied nothing
        self.i2s_data = bytearray()         # what was on the wire, int32 little endian, left and right
        self.i2s_segments: List[List] = []  # [start_ns, "data" or "zeros", frames], in the order sent
        self._wire_ns = self._enabled_ns = self._sent = 0
        self._deadline_us: Optional[int] = None
        self.sleeping = False

        self._lib = ctypes.CDLL(os.fspath(library))
        self._lib.emu_init.argtypes = [ctypes.POINTER(_Callbacks), ctypes.c_char_p]
        self._lib.emu_prefs_put_int.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int32]
        self._lib.emu_prefs_get_int.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int32]
        self._lib.emu_prefs_get_int.restype = ctypes.c_int32
        self._lib.emu_i2s_underruns.restype = ctypes.c_uint64
        self._callbacks = _Callbacks(_ADVANCE(self._advance), _I2C_WRITE(self._i2c_write), _I2C_READ(self._i2c_read),
                                     _GPIO_WRITE(self._gpio_write), _GPIO_READ(self._gpio_read),
                                     _ANALOG(self._analog), _SERIAL(self._serial_write), _I2S_WRITE(self._i2s_write),
                                     _I2S_STATE(self._i2s_state), _EVENT(self._event))
        root = os.path.abspath(os.fspath(sd_root)).replace("\\", "/") if sd_root is not None else ""
        self._lib.emu_init(ctypes.byref(self._callbacks), root.encode("utf-8"))
        atexit.register(self._lib.emu_shutdown)     # the globals of the sketch are destroyed at exit

    # ------------------------------------------------------------- running
    def setup(self, limit_ms: Optional[float] = None) -> int:
        """Runs ``setup()``.  ``limit_ms`` ends a setup that never returns."""
        self._deadline_us = None if limit_ms is None else int(limit_ms * 1000)
        return self._finish(self._lib.emu_setup())

    def loop(self) -> int:
        return self._finish(self._lib.emu_loop())

    def run_until(self, t_ms: float) -> int:
        """Calls ``loop()`` until the virtual time reaches ``t_ms`` or the firmware goes to deep sleep."""
        self._deadline_us = None
        limit = int(t_ms * 1000)
        while self.clock.now_us < limit:
            before = self.clock.now_us
            code = self.loop()
            if code != EMU_OK:
                return code
            if self.clock.now_us == before:        # a loop() that takes no time would never end the run
                self.clock.advance_us(1)
        return EMU_OK

    def _finish(self, code: int) -> int:
        if code == EMU_DEEP_SLEEP:
            self.sleeping = True
        return code

    # ---------------------------------------------------------- board parts
    def attach_i2c(self, device: object) -> None:
        self.i2c_devices.append(device)

    def watch(self, pin: int, callback: Callable[[int, int], None]) -> None:
        """``callback(level, t_us)`` on every write to an output pin."""
        self._watchers.setdefault(pin, []).append(callback)

    def pin_history(self, pin: int) -> List[Tuple[int, int]]:
        """(t_us, level) for every change of an output pin."""
        out: List[Tuple[int, int]] = []
        for t, p, level in self.pin_log:
            if p == pin and (not out or out[-1][1] != level):
                out.append((t, level))
        return out

    def set_pref(self, namespace: str, key: str, value: int) -> None:
        self._lib.emu_prefs_put_int(namespace.encode(), key.encode(), value)

    def get_pref(self, namespace: str, key: str, default: int = 0) -> int:
        return self._lib.emu_prefs_get_int(namespace.encode(), key.encode(), default)

    @property
    def serial(self) -> str:
        return self._serial.decode("utf-8", errors="replace")

    @property
    def serial_lines(self) -> List[str]:
        return self.serial.splitlines()

    @property
    def i2s_frames_dropped(self) -> int:
        """Frames still in the DMA buffer when the firmware disabled the channel: never played."""
        return sum(value for _, name, value in self.events if name == "i2s_frames_dropped")

    @property
    def i2s_underruns(self) -> int:
        return int(self._lib.emu_i2s_underruns())

    def i2s_words(self) -> List[Tuple[int, int]]:
        """Everything that was on the I2S data line, as (left, right) 32-bit words."""
        count = len(self.i2s_data) // 8
        flat = struct.unpack(f"<{2 * count}i", bytes(self.i2s_data[: 8 * count]))
        return list(zip(flat[0::2], flat[1::2]))

    # ------------------------------------------------------------ callbacks
    def _advance(self, us: int) -> None:
        self.clock.advance_us(us)
        if self._deadline_us is not None and self.clock.now_us >= self._deadline_us:
            self._lib.emu_stop()

    def _i2c_write(self, address: int, data, length: int) -> int:
        payload = bytes(data[:length])
        return 1 if any(dev.i2c_write(address, payload) for dev in self.i2c_devices) else 0

    def _i2c_read(self, address: int, data, length: int) -> int:
        for dev in self.i2c_devices:
            reply = dev.i2c_read(address, length)
            if reply is not None:
                reply = bytes(reply[:length]).ljust(length, b"\xff")
                ctypes.memmove(data, reply, length)
                return 1
        return 0

    def _gpio_write(self, pin: int, level: int) -> None:
        self.pins[pin] = level
        self.pin_log.append((self.clock.now_us, pin, level))
        for callback in self._watchers.get(pin, ()):
            callback(level, self.clock.now_us)

    def _gpio_read(self, pin: int) -> int:
        source = self.inputs.get(pin, self.pins.get(pin, 1))
        return int(bool(source() if callable(source) else source))

    def _analog(self, pin: int) -> int:
        source = self.analog_mv.get(pin, 2050)
        return int(source() if callable(source) else source)

    def _serial_write(self, data, length: int) -> None:
        self.serial_times.append((self.clock.now_us, len(self._serial)))
        self._serial += bytes(data[:length])

    def _event(self, name: bytes, value: int) -> None:
        text = name.decode()
        if text == "pin_mode":
            self.pin_modes[value >> 8] = value & 0xFF
        else:
            self.events.append((self.clock.now_us, text, value))

    def _i2s_state(self, enabled: int, sample_rate: int, slot_bits: int) -> None:
        self.i2s_enabled, self.i2s_sample_rate, self.i2s_slot_bits = bool(enabled), sample_rate, slot_bits
        self.events.append((self.clock.now_us, "i2s_enabled", enabled))
        self._enabled_ns, self._sent = self.clock.now_us * 1000, 0
        self._wire_ns = self._enabled_ns
        if self.dac is not None:
            self.dac.advance(self._wire_ns)

    def _i2s_write(self, frames, count: int, sample_rate: int, slot_bits: int) -> None:
        """Frames that have just left the transmitter, in order and without holes: while
        the channel is enabled the line never stops, and where the firmware supplied
        nothing the driver reports zero frames (``frames`` is NULL)."""
        if slot_bits != 32:
            raise NotImplementedError("only 32-bit slots are handled")
        if frames:
            self.i2s_frames += count
            self._put(ctypes.string_at(frames, count * 8), count, sample_rate, slot_bits, "data")
        else:
            self.i2s_gap_frames += count
            self._put(bytes(8 * count), count, sample_rate, slot_bits, "zeros")

    def _put(self, raw: bytes, count: int, sample_rate: int, slot_bits: int, kind: str) -> None:
        if self.i2s_segments and self.i2s_segments[-1][1] == kind:
            self.i2s_segments[-1][2] += count
        else:
            self.i2s_segments.append([self._wire_ns, kind, count])
        if self.keep_frames:
            self.i2s_data += raw
        if self.dac is not None:
            flat = struct.unpack(f"<{2 * count}i", raw)
            self.dac.feed_frames(self._wire_ns, sample_rate, list(zip(flat[0::2], flat[1::2])), slot_bits)
        self._sent += count
        self._wire_ns = self._enabled_ns + int(round(self._sent * 1e9 / sample_rate))
