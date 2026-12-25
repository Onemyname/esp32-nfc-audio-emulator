"""Stand-in for an audio library that plays a file from the SD card into I2S.

It streams WAV files only (no FLAC/MP3 decoder) and paces the stream with the
virtual clock, so the DAC model receives frames at the right moments.
"""

from __future__ import annotations

from typing import Callable, List, Optional, Tuple

from ..pcm5102a import I2sTransmitter, Pcm5102a
from ..wav import read_wav
from .arduino import Board

MAX_VOLUME = 21


class UnsupportedFormat(Exception):
    pass


class AudioI2s:
    def __init__(self, board: Board, dac: Pcm5102a, *, pins: bool = False, slot_bits: int = 32) -> None:
        self.board = board
        self.dac = dac
        self.pins = pins                # True: edge-level I2S (slow, exact); False: whole frames
        self.slot_bits = slot_bits
        self.volume = MAX_VOLUME
        self.on_eof: Optional[Callable[[], None]] = None
        self.played: List[Tuple[str, int]] = []   # (path, frames sent) per started file
        self._frames: List[Tuple[int, int]] = []
        self._bits = 16
        self._sent = 0
        self._start_us = 0
        self._tx: Optional[I2sTransmitter] = None
        self._t_ns = 0
        board.clock.on_advance(self._pump)

    def set_volume(self, volume: int) -> None:
        self.volume = max(0, min(MAX_VOLUME, volume))

    @property
    def running(self) -> bool:
        return self._tx is not None

    def connect_to_fs(self, path: str) -> bool:
        self.stop_song()
        data = self.board.files.get(path)
        if data is None:
            return False
        if not path.lower().endswith(".wav"):
            raise UnsupportedFormat(f"{path}: only WAV files can be streamed by the emulator")
        try:
            wav = read_wav(data)
        except Exception:
            return False
        self._frames, self._bits, self._sent = wav.frames, wav.bits, 0
        self._start_us = self.board.clock.now_us
        self._t_ns = self._start_us * 1000
        self._tx = I2sTransmitter(self.dac, wav.sample_rate, slot_bits=self.slot_bits,
                                  data_bits=wav.bits, pins=self.pins)
        self.played.append((path, 0))
        return True

    def stop_song(self) -> None:
        if self._tx is not None:
            self._tx = None
            self._frames = []

    def _pump(self, now_us: int) -> None:
        tx = self._tx
        if tx is None:
            self.dac.advance(now_us * 1000)
            return
        due = min(len(self._frames), int((now_us - self._start_us) * tx.sample_rate / 1_000_000))
        if due > self._sent:
            chunk = self._frames[self._sent:due]
            if self.volume != MAX_VOLUME:      # plain linear gain, not the library's curve
                chunk = [(l * self.volume // MAX_VOLUME, r * self.volume // MAX_VOLUME) for l, r in chunk]
            self._t_ns = tx.send(chunk, self._t_ns)
            self._sent = due
            self.played[-1] = (self.played[-1][0], self._sent)
        if self._sent >= len(self._frames):
            self._tx = None
            self._frames = []
            if self.on_eof:
                self.on_eof()
