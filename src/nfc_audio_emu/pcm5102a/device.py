"""Digital-side model of a TI PCM5102A: I2S receiver, clock checks, XSMT, standby.

The model looks at the three audio pins (BCK, LRCK, DIN) and at XSMT.  It
covers the wiring used on common breakout boards: SCK tied to ground (the
internal PLL makes the system clock from BCK), FMT low (I2S / Philips format).
Nothing analogue is modelled; the "output" is the received words with the mute
state applied.

Times are integer nanoseconds.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional, Sequence, Tuple

from ..wav import Comparison, compare_frames, write_wav

SUPPORTED_SAMPLE_RATES = (8000, 16000, 32000, 44100, 48000, 88200, 96000, 176400, 192000, 384000)


class DacState(Enum):
    STANDBY = "standby"  # no valid clocks: output off
    RUN = "run"          # clocks valid, XSMT high
    MUTE = "mute"        # clocks valid, XSMT low (soft mute done)


@dataclass
class Pcm5102aConfig:
    """Parameters of the model.  Check the numbers against the datasheet
    revision you use; see README, "Limitations"."""

    allowed_bck_ratios: Tuple[int, ...] = (32, 64)  # BCK per LRCK period in PLL (3-wire) mode
    sample_rate_tolerance: float = 0.02   # relative deviation from a supported rate
    lock_frames: int = 4                  # valid frames before the output opens
    halt_timeout_ns: int = 1_000_000      # no BCK edge for this long = clocks stopped
    soft_ramp_frames: int = 104           # length of the soft mute / unmute ramp
    automute_zero_frames: int = 1024      # zero frames on both channels before auto-mute


@dataclass
class DacEvent:
    t_ns: int
    frame: int
    text: str


class Pcm5102a:
    def __init__(self, config: Optional[Pcm5102aConfig] = None, *, xsmt: bool = True) -> None:
        self.config = config or Pcm5102aConfig()
        self.xsmt = xsmt
        self.state = DacState.STANDBY
        self.events: List[DacEvent] = []
        self.clock_errors: List[str] = []
        self.sample_rate: Optional[int] = None      # nominal rate the clocks lock to
        self.measured_sample_rate: Optional[float] = None
        self.bck_per_frame: Optional[int] = None
        self.slot_bits: Optional[int] = None
        self._left = array("q")
        self._right = array("q")
        self._gain_num = array("H")                 # output gain per frame, 0..soft_ramp_frames
        self._gain = 0
        self._zero_run = 0
        self.auto_muted = False
        self._reset_receiver()

    # ----------------------------------------------------------------- helpers
    def _reset_receiver(self) -> None:
        self._bck = 0
        self._ws_prev: Optional[int] = None
        self._synced = False
        self._word = 0
        self._bits = 0
        self._left_word: Optional[Tuple[int, int]] = None  # (value, bits)
        self._frame_start_ns: Optional[int] = None
        self._last_edge_ns: Optional[int] = None
        self._good_frames = 0

    def _log(self, t_ns: int, text: str) -> None:
        self.events.append(DacEvent(t_ns, len(self._left), text))

    def _clock_error(self, t_ns: int, text: str) -> None:
        if text not in self.clock_errors:
            self.clock_errors.append(text)
            self._log(t_ns, "clock error: " + text)
        self._good_frames = 0
        self._enter(DacState.STANDBY, t_ns)

    def _enter(self, state: DacState, t_ns: int) -> None:
        if state is not self.state:
            self.state = state
            self._log(t_ns, f"state: {state.value}")
            if state is DacState.STANDBY:
                self._gain = 0

    @property
    def frames_received(self) -> int:
        return len(self._left)

    @property
    def output_enabled(self) -> bool:
        return self.state is DacState.RUN and self._gain > 0 and not self.auto_muted

    # --------------------------------------------------------------- XSMT pin
    def set_xsmt(self, level: bool, t_ns: int) -> None:
        """XSMT: low = soft mute, high = soft un-mute."""
        level = bool(level)
        if level == self.xsmt:
            return
        self.xsmt = level
        self._log(t_ns, "XSMT high" if level else "XSMT low")
        if self.state is DacState.MUTE and level:
            self._enter(DacState.RUN, t_ns)

    # --------------------------------------------------------- time without clocks
    def advance(self, t_ns: int) -> None:
        """Tell the device what time it is, so it can notice stopped clocks."""
        if self._last_edge_ns is not None and t_ns - self._last_edge_ns > self.config.halt_timeout_ns:
            if self.state is not DacState.STANDBY:
                self._log(t_ns, "clocks stopped")
            self._enter(DacState.STANDBY, t_ns)
            self._reset_receiver()

    # ------------------------------------------------------------ pin level
    def on_pins(self, t_ns: int, bck: int, lrck: int, din: int) -> None:
        """Feed the pin levels after any change.  Data and LRCK are sampled on
        the rising edge of BCK."""
        rising = bck and not self._bck
        self._bck = bck
        if not rising:
            return
        if self._last_edge_ns is not None and t_ns - self._last_edge_ns > self.config.halt_timeout_ns:
            self.advance(t_ns)
        self._last_edge_ns = t_ns
        self._word = (self._word << 1) | (1 if din else 0)
        self._bits += 1
        if self._ws_prev is None:
            self._ws_prev = lrck
            return
        if lrck == self._ws_prev:
            return
        # LRCK changed: in I2S format this bit is still the LSB of the old word
        finished_channel, self._ws_prev = self._ws_prev, lrck
        word, bits = self._word, self._bits
        self._word, self._bits = 0, 0
        if not self._synced:               # first, partial word after start-up
            self._synced = True
            self._left_word = None
            if lrck == 0:                  # the left channel starts with the next bit
                self._frame_start_ns = t_ns
            return
        if finished_channel == 0:
            self._left_word = (word, bits)
            return
        start_ns, self._frame_start_ns = self._frame_start_ns, t_ns
        if self._left_word is None:
            return
        (left, left_bits), self._left_word = self._left_word, None
        if left_bits != bits:
            self._clock_error(t_ns, f"LRCK duty is not 50 %: {left_bits} and {bits} BCK per channel")
            return
        period_ns = t_ns - start_ns if start_ns is not None else None
        self._frame(t_ns, _signed(left, bits), _signed(word, bits), bits, period_ns)

    # ---------------------------------------------------------- frame level
    def feed_frames(self, t_ns: int, sample_rate: float, frames: Sequence[Tuple[int, int]],
                    slot_bits: int = 32) -> int:
        """Shortcut for long runs: deliver whole frames as if they had arrived
        on the pins at ``sample_rate`` with ``slot_bits`` BCK per channel.
        Returns the time after the last frame."""
        period_ns = int(round(1e9 / sample_rate))
        if self._last_edge_ns is not None and t_ns - self._last_edge_ns > self.config.halt_timeout_ns:
            self.advance(t_ns)
        for left, right in frames:
            t_ns += period_ns
            self._last_edge_ns = t_ns
            self._frame(t_ns, left, right, slot_bits, period_ns)
        return t_ns

    # ------------------------------------------------------------ core logic
    def _frame(self, t_ns: int, left: int, right: int, slot_bits: int, period_ns: Optional[int]) -> None:
        cfg = self.config
        ratio = 2 * slot_bits
        if ratio not in cfg.allowed_bck_ratios:
            self._clock_error(t_ns, f"BCK/LRCK ratio {ratio} is not one of {cfg.allowed_bck_ratios}")
            return
        if period_ns:
            measured = 1e9 / period_ns
            nominal = min(SUPPORTED_SAMPLE_RATES, key=lambda r: abs(r - measured))
            if abs(measured - nominal) / nominal > cfg.sample_rate_tolerance:
                self._clock_error(t_ns, f"sample rate {measured:.0f} Hz is not a supported rate")
                return
            if self.sample_rate is not None and nominal != self.sample_rate and self._good_frames:
                self._log(t_ns, f"sample rate changed to {nominal} Hz")
                self._good_frames = 0
                self._enter(DacState.STANDBY, t_ns)
            self.sample_rate, self.measured_sample_rate = nominal, measured
        self.bck_per_frame, self.slot_bits = ratio, slot_bits
        self._good_frames += 1
        if self.state is DacState.STANDBY and self._good_frames >= cfg.lock_frames:
            self._log(t_ns, f"clocks locked: {self.sample_rate} Hz, BCK = {ratio} fs")
            self._enter(DacState.RUN if self.xsmt else DacState.MUTE, t_ns)
        # soft mute ramp and zero-data detection run on LRCK periods
        if self.state is DacState.STANDBY:
            self._gain = 0
        elif self.xsmt and self._gain < cfg.soft_ramp_frames:
            self._gain += 1
        elif not self.xsmt and self._gain > 0:
            self._gain -= 1
            if self._gain == 0:
                self._enter(DacState.MUTE, t_ns)
        if left == 0 and right == 0:
            self._zero_run += 1
            if self._zero_run == cfg.automute_zero_frames and not self.auto_muted:
                self.auto_muted = True
                self._log(t_ns, "auto-mute: zero data")
        else:
            self._zero_run = 0
            if self.auto_muted:
                self.auto_muted = False
                self._log(t_ns, "auto-mute released")
        # words are kept left-justified in 32 bits whatever the slot width
        shift = 32 - slot_bits
        self._left.append(left << shift)
        self._right.append(right << shift)
        self._gain_num.append(0 if self.auto_muted else self._gain)

    # ---------------------------------------------------------------- results
    def received(self, bits: int = 32, start: int = 0, stop: Optional[int] = None) -> List[Tuple[int, int]]:
        """Words as received on DIN, cut to the top ``bits`` bits."""
        shift = 32 - bits
        return [(l >> shift, r >> shift) for l, r in zip(self._left[start:stop], self._right[start:stop])]

    def low_bits_used(self, bits: int) -> bool:
        """True if any received word has something below its top ``bits`` bits."""
        mask = (1 << (32 - bits)) - 1
        return any(l & mask or r & mask for l, r in zip(self._left, self._right))

    def output(self, bits: int = 32) -> List[Tuple[int, int]]:
        """What reaches the converter: received words scaled by the mute ramp
        (zero while in standby or muted)."""
        full, shift = self.config.soft_ramp_frames, 32 - bits
        return [((l * g // full) >> shift, (r * g // full) >> shift)
                for l, r, g in zip(self._left, self._right, self._gain_num)]

    def audible_ranges(self) -> List[Tuple[int, int]]:
        """Frame ranges [start, stop) during which the output is not fully muted."""
        ranges, start = [], None
        for i, g in enumerate(self._gain_num):
            if g and start is None:
                start = i
            elif not g and start is not None:
                ranges.append((start, i))
                start = None
        if start is not None:
            ranges.append((start, len(self._gain_num)))
        return ranges

    def write_wav(self, target, bits: int = 16, *, what: str = "received") -> None:
        if self.sample_rate is None:
            raise RuntimeError("no valid clocks were seen, the sample rate is unknown")
        frames = self.received(bits) if what == "received" else self.output(bits)
        write_wav(target, self.sample_rate, frames, bits)

    def compare(self, reference: Sequence[Tuple[int, int]], bits: int = 16, *, start: int = 0) -> Comparison:
        """Bit-exact comparison of the received stream (from frame ``start``)
        with a reference given as ``bits``-bit samples."""
        if self.low_bits_used(bits):
            return Comparison(False, 0, None, f"received words carry data below the top {bits} bits")
        return compare_frames(self.received(bits, start, start + len(reference)), reference)


def _signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value & (1 << (bits - 1)) else value
