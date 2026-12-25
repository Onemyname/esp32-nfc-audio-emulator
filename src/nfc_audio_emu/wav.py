"""Small WAV helpers on top of the standard library (PCM 16/24/32 bit, mono or stereo)."""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass
from typing import BinaryIO, List, Optional, Sequence, Tuple, Union

Frames = Sequence[Tuple[int, int]]
Source = Union[str, bytes, BinaryIO]


@dataclass
class WavData:
    sample_rate: int
    bits: int
    frames: List[Tuple[int, int]]  # stereo; mono files are copied to both channels


def read_wav(source: Source) -> WavData:
    handle = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    with wave.open(handle, "rb") as w:
        channels, width, rate, count = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(count)
    if width not in (2, 3, 4) or channels not in (1, 2):
        raise ValueError("only 16/24/32-bit PCM, mono or stereo")
    step = width * channels
    frames = []
    for i in range(0, len(raw) - step + 1, step):
        left = int.from_bytes(raw[i:i + width], "little", signed=True)
        right = int.from_bytes(raw[i + width:i + 2 * width], "little", signed=True) if channels == 2 else left
        frames.append((left, right))
    return WavData(rate, width * 8, frames)


def wav_bytes(sample_rate: int, frames: Frames, bits: int = 16) -> bytes:
    buffer = io.BytesIO()
    write_wav(buffer, sample_rate, frames, bits)
    return buffer.getvalue()


def write_wav(target: Union[str, BinaryIO], sample_rate: int, frames: Frames, bits: int = 16) -> None:
    width = bits // 8
    raw = bytearray()
    for left, right in frames:
        raw += left.to_bytes(width, "little", signed=True) + right.to_bytes(width, "little", signed=True)
    with wave.open(target, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(width)
        w.setframerate(sample_rate)
        w.writeframes(bytes(raw))


@dataclass
class Comparison:
    equal: bool
    compared: int
    first_mismatch: Optional[int] = None
    detail: str = ""

    def __bool__(self) -> bool:
        return self.equal


def compare_frames(received: Frames, reference: Frames) -> Comparison:
    """Bit-exact comparison of two stereo streams."""
    for i, (a, b) in enumerate(zip(received, reference)):
        if tuple(a) != tuple(b):
            return Comparison(False, i, i, f"frame {i}: received {tuple(a)}, reference {tuple(b)}")
    if len(received) != len(reference):
        n = min(len(received), len(reference))
        return Comparison(False, n, n, f"length differs: received {len(received)}, reference {len(reference)} frames")
    return Comparison(True, len(reference))
