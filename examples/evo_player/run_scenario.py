"""Scenario: a record with a tag is put on the turning platter, a track plays,
the record is taken away, the player stops.

    python examples/evo_player/run_scenario.py [--pins] [--wav out.wav]

``--pins`` simulates every BCK edge (slow, a few seconds of audio take a while).
"""

from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "src")]

from nfc_audio_emu.pn532 import Tag, TagField, rotating  # noqa: E402
from nfc_audio_emu.wav import read_wav  # noqa: E402

from rig import album_files, build_rig, tone  # noqa: E402

UID = "04A2B3C4D5E680"
SAMPLE_RATE = 44100


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--pins", action="store_true", help="edge-level I2S instead of whole frames")
    parser.add_argument("--wav", help="write what the DAC received to this WAV file")
    args = parser.parse_args()

    # the record is on the platter from 1 s to 9 s; one turn takes 2.4 s and
    # the tag is over the antenna for 0.6 s of it
    field = TagField().add(Tag.ntag21x(UID), rotating(2.4, 0.6, start_s=1.0, stop_s=9.0))
    track_seconds = 1.0 if args.pins else 30.0
    files = album_files(UID, "/album", {"01 tone.wav": tone(SAMPLE_RATE, track_seconds, 440.0)}, SAMPLE_RATE)
    rig = build_rig(field, files, pins=args.pins)

    rig.player.setup()
    rig.player.run_until(25_000)

    print("--- serial log of the player ---")
    print("\n".join(rig.board.serial))
    print("--- DAC events ---")
    for event in rig.dac.events:
        print(f"[{event.t_ns / 1e9:8.3f}] frame {event.frame:7d}  {event.text}")
    print("--- summary ---")
    pn, dac = rig.pn532, rig.dac
    total_us = rig.board.clock.now_us
    print(f"NFC polls: {rig.player.polls}, with a tag: {rig.player.polls_found}")
    print(f"PN532: {pn.stats.commands} commands, {pn.stats.activation_attempts} activation attempts, "
          f"{pn.stats.aborted_commands} responses never read by the host, {pn.stats.protocol_errors} protocol errors")
    print(f"RF field on for {100 * pn.rf_on_time_us() / total_us:.1f} % of the time")
    print(f"DAC: {dac.frames_received} frames at {dac.sample_rate} Hz, BCK = {dac.bck_per_frame} fs, "
          f"clock errors: {dac.clock_errors or 'none'}, final state: {dac.state.value}")

    reference = read_wav(files["/album/01 tone.wav"]).frames[:dac.frames_received]
    result = dac.compare(reference, bits=16)
    print(f"bit-exact against the file on the card ({result.compared} frames): {'OK' if result else result.detail}")
    if args.wav:
        dac.write_wav(args.wav, bits=16)
        print(f"written {args.wav}")
    ok = bool(result) and not dac.clock_errors and not rig.player.motor_on and not rig.audio.running
    print("RESULT:", "pass" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
