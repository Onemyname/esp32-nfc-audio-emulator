"""Runs the record player logic through its checks and prints a verdict for each.

    python examples/evo_player/check_firmware.py [--first-version]

``--first-version`` runs the logic as it was before the fixes.

Everything here exercises the Python port of the logic on the chip models, not
the C++ of the sketch; ``check_native.py`` runs the same checks on the real C++.
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "src")]

from nfc_audio_emu.host import DeepSleep  # noqa: E402
from nfc_audio_emu.pn532 import Pn532Timing, Tag, TagField, parse_frame, rotating  # noqa: E402

from player import PIN_DAC_MUTE, PIN_MOTOR_IN1, PIN_MOTOR_SLEEP, FatalError  # noqa: E402
from rig import album_files, build_rig, tone  # noqa: E402

UID = "04A2B3C4D5E680"
RATE = 8000
results = []
FIRST = "--first-version" in sys.argv
_build = build_rig


def build_rig(*args, **kwargs):  # noqa: F811
    kwargs.setdefault("first_version", FIRST)
    return _build(*args, **kwargs)


def report(number: int, title: str, ok: bool, detail: str) -> None:
    results.append(ok)
    print(f"{number}. {'PASS' if ok else 'FAIL'}  {title}\n      {detail}")


def lines(rig):
    return [line.split("] ", 1)[1] for line in rig.board.serial]


def commands(rig):
    """(time in ms, command code, parameters) for every command frame on the bus."""
    out = []
    for t in rig.pn532.transcript:
        if t.direction == "W":
            frame = parse_frame(t.data)
            if frame.data:
                out.append((t.t_us / 1000, frame.data[0], frame.data[1:]))
    return out


def check_1_start() -> None:
    rig = build_rig(TagField(), {"/albums.csv": b""})
    rig.player.setup()
    ok = lines(rig) == ["ready: put a record on"] and rig.pn532.stats.protocol_errors == 0
    no_card = build_rig(TagField(), {})
    no_card.board.sd_present = False
    no_reader = build_rig(TagField(), {})
    no_reader.board.i2c.devices.clear()
    fatal = []
    for rig2 in (no_card, no_reader):
        try:
            rig2.player.setup()
            fatal.append(None)
        except FatalError as exc:
            fatal.append(str(exc))
    ok = ok and all(fatal)
    report(1, "start-up", ok, f"ready after {rig.board.clock.now_ms:.0f} ms; without card: {fatal[0]!r}; "
                              f"without reader: {fatal[1]!r}")


def check_2_album() -> None:
    tracks = {"03 c.wav": tone(RATE, 0.3, 660), "01 a.wav": tone(RATE, 0.4, 440), "02 b.wav": tone(RATE, 0.2, 880)}
    rig = build_rig(TagField().add(Tag.ntag21x(UID)), album_files(UID, "/album", tracks, RATE))
    rig.player.setup()
    rig.player.run_until(600)
    motor_during = (rig.board.pins.get(PIN_MOTOR_IN1), rig.board.pins.get(PIN_MOTOR_SLEEP))
    rig.player.run_until(4000)
    order = [path for path, _ in rig.audio.played]
    motor_after = (rig.board.pins.get(PIN_MOTOR_IN1), rig.board.pins.get(PIN_MOTOR_SLEEP))
    ok = (motor_during == (1, 1) and motor_after == (0, 0) and "album finished" in lines(rig)
          and order == ["/album/01 a.wav", "/album/02 b.wav", "/album/03 c.wav"])
    report(2, "known tag: motor on, tracks in name order, motor off", ok,
           f"IN1/SLEEP while playing {motor_during}, after the album {motor_after}; order {order}")


def check_3_rotation() -> None:
    rows, worst = [], 0
    for period in (2.4, 3.0, 3.6, 4.3):
        for window in (0.1, 0.2, 0.3, 0.4):
            false_stops = 0
            seen = total = 0
            for phase in (0.0, 0.71):        # different alignment of platter and poll timer
                field = TagField().add(Tag.ntag21x(UID), rotating(period, window, phase_s=phase, stop_s=120.0))
                files = album_files(UID, "/album", {"01.wav": tone(RATE, 200, 440)}, RATE)
                rig = build_rig(field, files)
                rig.player.setup()
                rig.player.run_until(119_000)
                false_stops += lines(rig).count("record removed")
                seen += rig.player.polls_found
                total += int(119 / period)
            rows.append((period, window, false_stops, seen / total))
            worst = max(worst, false_stops)
    # removal: the last pass of the tag is 19.2-19.6 s, the stop must follow 12 s after the last sighting
    field = TagField().add(Tag.ntag21x(UID), rotating(2.4, 0.4, stop_s=20.0))
    rig = build_rig(field, album_files(UID, "/album", {"01.wav": tone(RATE, 200, 440)}, RATE))
    rig.player.setup()
    rig.player.run_until(40_000)
    stop_ms = rig.board.pin_history(PIN_MOTOR_IN1)[-1][0] / 1000
    removal_ok = lines(rig).count("record removed") == 1 and 19_200 + 12_000 <= stop_ms <= 19_600 + 12_000 + 400
    removal_ok = removal_ok and not rig.player.motor_on
    print("      period  window  false stops in 2 x 119 s  tag sightings per turn")
    for period, window, stops, rate in rows:
        print(f"      {period:4.1f} s  {window * 1000:3.0f} ms  {stops:12d}  {rate:20.2f}")
    report(3, "rotating tag: no false stop; removal stops after 12 s", worst == 0 and removal_ok,
           f"false stops in the worst cell: {worst}; after removal the motor stopped "
           f"at {stop_ms / 1000:.2f} s, last pass of the tag 19.20-19.60 s")


def check_4_unknown() -> None:
    files = album_files(UID, "/album", {"01.wav": tone(RATE, 1, 440)}, RATE)
    rig = build_rig(TagField().add(Tag.ntag21x("04FFEEDDCCBBAA"), rotating(2.4, 0.4)), files)
    rig.player.setup()
    rig.player.run_until(30_000)
    log = rig.board.files.get("/unknown_tags.txt", b"")
    ok = log == b"04FFEEDDCCBBAA\r\n" and not rig.player.motor_on and rig.dac.frames_received == 0
    report(4, "unknown tag is written down once", ok, f"file content {log!r} after {rig.player.polls_found} sightings")


def check_5_field() -> None:
    field = TagField().add(Tag.ntag21x(UID), rotating(2.4, 0.4))
    rig = build_rig(field, album_files(UID, "/album", {"01.wav": tone(RATE, 60, 440)}, RATE))
    rig.player.setup()
    start = len(commands(rig))
    rig.player.run_until(30_000)
    cmds = commands(rig)[start:]
    polls = [t for t, code, _ in cmds if code == 0x4A]
    pairs_ok = all(cmds[i][1] == 0x4A and cmds[i + 1][1] == 0x32 and cmds[i + 1][2] == b"\x01\x00"
                   for i in range(0, len(cmds) - 1, 2))
    gaps = [b - a for a, b in zip(polls, polls[1:])]
    duty = rig.pn532.rf_on_time_us() / rig.board.clock.now_us
    want = rig.player.NFC_POLL_MS
    ok = pairs_ok and len(cmds) % 2 == 0 and want <= min(gaps) and max(gaps) <= want + 10 and not rig.pn532.rf_on
    report(5, f"field off after every poll, poll every {want} ms", ok,
           f"{len(polls)} polls, interval {min(gaps):.1f}-{max(gaps):.1f} ms, every poll followed by "
           f"RFConfiguration 01 00: {pairs_ok}; field on {100 * duty:.1f} % of the time (model timing)")


def check_6_sleep() -> None:
    details, ok = [], True
    for name, setup in (("battery 3.40 V", lambda r: setattr(r.board, "battery_mv", 3400)),
                        ("10 minutes idle", lambda r: None)):
        for needs_read in ((True, False) if FIRST else (True,)):
            rig = build_rig(TagField(), {}, timing=Pn532Timing(power_down_needs_read=needs_read))
            setup(rig)
            rig.player.setup()
            try:
                rig.player.run_until(700_000)
                slept = False
            except DeepSleep:
                slept = True
            t_sleep = rig.board.clock.now_ms
            mute = rig.board.pin_history(PIN_DAC_MUTE)[-1]
            last = commands(rig)[-1]
            rig.board.delay(100)
            _ = rig.pn532.irq
            sent = last[1] == 0x16 and last[2] == b"\x80"
            ok = ok and slept and mute[1] == 0 and mute[0] / 1000 < last[0] and sent and rig.pn532.powered_down
            details.append(f"{name}: sleep at {t_sleep / 1000:.1f} s, XSMT low {last[0] - mute[0] / 1000:.0f} ms before "
                           f"PowerDown, PowerDown 16 80 sent: {sent}, reader asleep afterwards "
                           f"(needs_read={needs_read}): {rig.pn532.powered_down}")
    report(6, "low battery / idle -> deep sleep, XSMT low and PowerDown first", ok, "\n      ".join(details))


def check_7_bit_exact() -> None:
    track = tone(44100, 1.0, 1000.0, amplitude=32767)
    rig = build_rig(TagField().add(Tag.ntag21x(UID)), album_files(UID, "/album", {"01.wav": track}, 44100), pins=True)
    rig.player.setup()
    rig.player.run_until(2000)
    result = rig.dac.compare(track, bits=16)
    ok = bool(result) and rig.dac.frames_received == len(track) and not rig.dac.clock_errors and rig.player.volume == 21
    report(7, "I2S stream at volume 21 equals the file bit for bit", ok,
           f"{rig.dac.frames_received} frames, {rig.dac.sample_rate} Hz, BCK = {rig.dac.bck_per_frame} fs, edge-level "
           f"I2S; comparison: {'equal' if result else result.detail} (WAV pass-through, no decoder involved)")


def check_8_standing_platter() -> None:
    """Record put on a platter that does not turn, tag away from the antenna; a button is pressed."""
    files = album_files(UID, "/album", {"01.wav": tone(RATE, 30, 440)}, RATE)
    rig = build_rig(TagField(), files)
    rig.pn532.field.add(Tag.ntag21x(UID), lambda t: t > 8 and rig.player.motor_on and rotating(4.3, 0.1, phase_s=2.0)(t))
    rig.board.inputs[17] = lambda: not 20_000 <= rig.board.clock.now_ms < 20_100
    rig.player.setup()
    rig.player.run_until(30_000)
    ok = rig.player.current_uid == UID and rig.audio.running
    report(8, "record on a standing platter is found", ok,
           f"playing at 30 s: {rig.audio.running}; log: {lines(rig)}")


if __name__ == "__main__":
    for check in (check_1_start, check_2_album, check_3_rotation, check_4_unknown, check_5_field,
                  check_6_sleep, check_7_bit_exact, check_8_standing_platter):
        check()
    print(f"{sum(results)} of {len(results)} checks passed")
    sys.exit(0 if all(results) else 1)
