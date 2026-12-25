"""I2S master transmitter: turns PCM frames into BCK / LRCK / DIN activity.

It stands in for the I2S peripheral of the microcontroller.  ``pins=True``
drives the DAC model edge by edge; ``pins=False`` hands over whole frames and
is meant for long scenarios where edge-level simulation would be too slow.
"""

from __future__ import annotations

from typing import Sequence, Tuple

from .device import Pcm5102a


class I2sTransmitter:
    def __init__(self, dac: Pcm5102a, sample_rate: float, *, slot_bits: int = 32, data_bits: int = 16,
                 philips: bool = True, pins: bool = True) -> None:
        if data_bits > slot_bits:
            raise ValueError("data does not fit into the slot")
        self.dac = dac
        self.sample_rate = sample_rate
        self.slot_bits = slot_bits
        self.data_bits = data_bits
        self.philips = philips      # False = left-justified: no one-bit delay after LRCK
        self.pins = pins
        self._ws = 1                # idle level before the first frame
        self._din = 0
        self.frames_sent = 0
        self._started = False

    def stop(self) -> None:
        """Clocks stop (the I2S channel is disabled); the next ``send`` restarts them."""
        self._started = False

    def send(self, frames: Sequence[Tuple[int, int]], t_ns: int) -> int:
        """Clock out ``frames`` starting at ``t_ns``; returns the end time."""
        shift = self.slot_bits - self.data_bits
        mask = (1 << self.slot_bits) - 1
        self.frames_sent += len(frames)
        if not self.pins:
            words = [(left << shift, right << shift) for left, right in frames]
            return self.dac.feed_frames(t_ns, self.sample_rate, words, self.slot_bits)
        n = self.slot_bits
        frame_ns = 1e9 / self.sample_rate
        bit_ns = frame_ns / (2 * n)
        on_pins = self.dac.on_pins
        delay = 1 if self.philips else 0
        base = float(t_ns)
        if not self._started:
            # the clocks start half a frame before the data, with LRCK high and
            # DIN low, so the receiver sees a clean LRCK edge before the first word
            self._started = True
            for i in range(n, 2 * n):
                t = base + (i - 2 * n) * bit_ns
                self._ws = 0 if ((i + delay) % (2 * n)) < n else 1
                on_pins(int(t), 0, self._ws, 0)
                on_pins(int(t + bit_ns / 2), 1, self._ws, 0)
        for left, right in frames:
            stream = (((left << shift) & mask) << n) | ((right << shift) & mask)   # 2n bits, MSB first
            for i in range(2 * n):
                t = base + i * bit_ns
                # LRCK and DIN change on the falling edge of BCK
                self._ws = 0 if ((i + delay) % (2 * n)) < n else 1
                self._din = (stream >> (2 * n - 1 - i)) & 1
                on_pins(int(t), 0, self._ws, self._din)
                on_pins(int(t + bit_ns / 2), 1, self._ws, self._din)
            base += frame_ns
        return int(round(base))
