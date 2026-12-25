"""Wires the player port to the emulated PN532 and PCM5102A."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from nfc_audio_emu.host import AdafruitPn532, AudioI2s, Board
from nfc_audio_emu.pcm5102a import Pcm5102a
from nfc_audio_emu.pn532 import Pn532, Pn532Timing, TagField
from nfc_audio_emu.wav import wav_bytes

from player import PIN_DAC_MUTE, EvoPlayer


def tone(sample_rate: int, seconds: float, hz: float, amplitude: int = 12000) -> List[Tuple[int, int]]:
    """Stereo test signal: a sine on the left, the same sine inverted on the right."""
    count = int(sample_rate * seconds)
    return [(s, -s) for s in (int(amplitude * math.sin(2 * math.pi * hz * i / sample_rate)) for i in range(count))]


@dataclass
class Rig:
    board: Board
    pn532: Pn532
    dac: Pcm5102a
    audio: AudioI2s
    player: EvoPlayer


def build_rig(tag_field: TagField, files: Dict[str, bytes], *, pins: bool = False,
              timing: Optional[Pn532Timing] = None, first_version: bool = False) -> Rig:
    board = Board()
    board.files.update(files)
    pn532 = Pn532(board.clock, tag_field, timing)
    board.i2c.attach(pn532)
    dac = Pcm5102a(xsmt=False)
    board.watch(PIN_DAC_MUTE, lambda level, t_us: dac.set_xsmt(bool(level), t_us * 1000))
    audio = AudioI2s(board, dac, pins=pins)
    make = EvoPlayer.first_version if first_version else EvoPlayer
    player = make(board, AdafruitPn532(board), audio)
    return Rig(board, pn532, dac, audio, player)


def album_files(uid_hex: str, folder: str, tracks: Dict[str, List[Tuple[int, int]]],
                sample_rate: int) -> Dict[str, bytes]:
    files = {"/albums.csv": f"{uid_hex};{folder}\n".encode()}
    for name, frames in tracks.items():
        files[f"{folder}/{name}"] = wav_bytes(sample_rate, frames, 16)
    return files
