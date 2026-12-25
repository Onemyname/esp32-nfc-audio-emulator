"""Runs the real C++ of the record player sketch through the same eight checks
as ``check_firmware.py`` runs on the Python port.

    python examples/evo_player/check_native.py --sketch path/to/evo_player.ino \
        --libdeps path/to/.pio/libdeps/<env> --arduino-core path/to/framework-arduinoespressif32 \
        [--real-flac some.flac] [--only 3] [--jobs 4]

The sketch, Adafruit PN532, Adafruit BusIO and ESP32-audioI2S are compiled for
the host by ``native/build.py``; nothing of them is stored in this repository.
The chips are the Python models, time is virtual.  Every run is a separate
process, because a sketch keeps its state in globals.

The checks judge what can be seen from outside the firmware: the serial log,
the pins, the I2C traffic, the I2S stream and the files on the card.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(HERE), str(ROOT / "src"), str(ROOT / "native")]

from nfc_audio_emu.native import EMU_DEEP_SLEEP, EMU_OK, EMU_STOPPED, NativeFirmware  # noqa: E402
from nfc_audio_emu.pcm5102a import Pcm5102a  # noqa: E402
from nfc_audio_emu.pn532 import Pn532, Tag, TagField, parse_frame, rotating  # noqa: E402
from nfc_audio_emu.wav import write_wav  # noqa: E402

from rig import tone  # noqa: E402

UID = "04A2B3C4D5E680"
PIN_BATTERY, PIN_DAC_MUTE, PIN_MOTOR_IN1, PIN_MOTOR_SLEEP, PIN_VOL_DOWN, PIN_VOL_UP = 3, 4, 15, 16, 17, 18
READY, REMOVED, FINISHED = "готов: положи пластинку", "пластинку сняли", "альбом закончился"
RATE = 8000        # long runs use a low sample rate to keep the files small


# --------------------------------------------------------------------- workers
def make(lib, sd, field=None, *, dac=False, keep=False, reader=True):
    model = Pcm5102a(xsmt=False) if dac else None
    fw = NativeFirmware(lib, sd, dac=model, keep_frames=keep)
    pn532 = Pn532(fw.clock, field if field is not None else TagField())
    if reader:
        fw.attach_i2c(pn532)
    if model is not None:
        fw.watch(PIN_DAC_MUTE, lambda level, t_us: model.set_xsmt(bool(level), t_us * 1000))
    return fw, pn532, model


def card(folder, tracks=None, uid=UID, rate=RATE):
    """A card with albums.csv and one album of WAV files."""
    sd = Path(folder)
    (sd / "album").mkdir(parents=True, exist_ok=True)
    (sd / "albums.csv").write_text(f"{uid};/album\n", encoding="utf-8")
    for name, frames in (tracks or {}).items():
        write_wav(str(sd / "album" / name), rate, frames, 16)
    return str(sd)


def commands(pn532):
    out = []
    for t in pn532.transcript:
        if t.direction == "W":
            frame = parse_frame(t.data)
            if frame.data:
                out.append((t.t_us / 1000, frame.data[0], bytes(frame.data[1:]).hex()))
    return out


def motor(fw):
    return [fw.pins.get(PIN_MOTOR_IN1), fw.pins.get(PIN_MOTOR_SLEEP)]


def w_start(lib, tmp, kind):
    sd = None if kind == "no_card" else card(tmp)
    fw, pn532, _ = make(lib, sd, reader=kind != "no_reader")
    code = fw.setup(limit_ms=10_000)
    return {"code": code, "lines": fw.serial_lines, "t_ms": fw.clock.now_ms, "motor": fw.pin_history(PIN_MOTOR_IN1),
            "protocol_errors": pn532.stats.protocol_errors, "mute": fw.pins.get(PIN_DAC_MUTE)}


def w_album(lib, tmp):
    tracks = {"03 c.wav": tone(44100, 0.7, 660), "01 a.wav": tone(44100, 1.5, 440), "02 b.wav": tone(44100, 1.0, 880)}
    fw, pn532, _ = make(lib, card(tmp, tracks, rate=44100), TagField().add(Tag.ntag21x(UID)))
    fw.setup(limit_ms=10_000)
    fw.run_until(2000)
    during = motor(fw)
    fw.run_until(8000)
    stop = fw.pin_history(PIN_MOTOR_IN1)[-1][0] / 1000
    return {"during": during, "after": motor(fw), "lines": fw.serial_lines, "frames": fw.i2s_frames, "stop_ms": stop,
            "expected_frames": sum(len(f) for f in tracks.values()), "underruns": fw.i2s_underruns,
            "gap_frames": fw.i2s_gap_frames, "dropped": fw.i2s_frames_dropped,
            "i2s": [(t / 1000, n, v) for t, n, v in fw.events if n in ("i2s_enabled", "i2s_frames_dropped")]}


def w_rotation(lib, tmp, period, window, phase, stop_s, until_ms):
    field = TagField().add(Tag.ntag21x(UID), rotating(period, window, phase_s=phase, stop_s=stop_s))
    fw, pn532, _ = make(lib, card(tmp, {"01.wav": tone(RATE, 200, 440)}), field)
    fw.setup(limit_ms=10_000)
    fw.run_until(until_ms)
    history = fw.pin_history(PIN_MOTOR_IN1)
    return {"removed": fw.serial_lines.count(REMOVED), "found": pn532.stats.targets_found, "motor": motor(fw),
            "last_motor_change_ms": history[-1][0] / 1000, "frames": fw.i2s_frames, "underruns": fw.i2s_underruns,
            "lines": fw.serial_lines[:6]}


def w_unknown(lib, tmp):
    sd = card(tmp, {"01.wav": tone(RATE, 1, 440)})
    fw, pn532, _ = make(lib, sd, TagField().add(Tag.ntag21x("04FFEEDDCCBBAA"), rotating(2.4, 0.4)))
    fw.setup(limit_ms=10_000)
    fw.run_until(30_000)
    path = Path(sd) / "unknown_tags.txt"
    return {"file": path.read_bytes().decode("latin-1") if path.exists() else None, "found": pn532.stats.targets_found,
            "motor": motor(fw), "motor_history": fw.pin_history(PIN_MOTOR_IN1), "frames": fw.i2s_frames,
            "lines": fw.serial_lines[:4]}


def w_field(lib, tmp):
    field = TagField().add(Tag.ntag21x(UID), rotating(2.4, 0.4))
    fw, pn532, _ = make(lib, card(tmp, {"01.wav": tone(RATE, 60, 440)}), field)
    fw.setup(limit_ms=10_000)
    start = len(commands(pn532))
    fw.run_until(30_000)
    cmds = commands(pn532)[start:]
    polls = [t for t, code, _ in cmds if code == 0x4A]
    gaps = [b - a for a, b in zip(polls, polls[1:])]
    pairs = all(cmds[i][1] == 0x4A and cmds[i + 1][1] == 0x32 and cmds[i + 1][2] == "0100"
                for i in range(0, len(cmds) - 1, 2))
    return {"polls": len(polls), "min_gap": min(gaps), "max_gap": max(gaps), "pairs": pairs, "even": len(cmds) % 2 == 0,
            "duty": pn532.rf_on_time_us() / fw.clock.now_us, "rf_on": pn532.rf_on,
            "protocol_errors": pn532.stats.protocol_errors, "setup_commands": [c[1:] for c in commands(pn532)[:start]]}


def w_sleep(lib, tmp, kind):
    fw, pn532, _ = make(lib, card(tmp))
    if kind == "battery":
        fw.analog_mv[PIN_BATTERY] = 1700          # 3.40 V behind the 1:2 divider
    fw.setup(limit_ms=10_000)
    code = fw.run_until(700_000)
    t_sleep = fw.clock.now_ms
    mute = fw.pin_history(PIN_DAC_MUTE)[-1]
    last = commands(pn532)[-1]
    reads_after = [t.t_us / 1000 for t in pn532.transcript if t.direction == "R" and t.t_us / 1000 >= last[0]]
    fw.clock.advance_ms(100)
    _ = pn532.irq
    return {"code": code, "t_sleep_ms": t_sleep, "mute_level": mute[1], "mute_ms": mute[0] / 1000, "last_command": last,
            "reads_after_powerdown": len(reads_after), "powered_down": pn532.powered_down, "motor": motor(fw),
            "events": [(name, value) for _, name, value in fw.events if not name.startswith("i2s")],
            "lines": fw.serial_lines}


def _noise(seed, count, bits):
    """Tone plus noise, full scale now and then: residuals of every size for the decoder."""
    rng, top = random.Random(seed), (1 << (bits - 1)) - 1
    out = []
    for i in range(count):
        a = int(top * 0.6 * ((i * 441 % 44100) / 22050 - 1))
        left = max(-top - 1, min(top, a + rng.randint(-top // 3, top // 3)))
        right = max(-top - 1, min(top, -a + rng.randint(-top // 5, top // 5)))
        if i % 9973 == 0:
            left, right = top, -top - 1
        out.append((left, right))
    return out


def _range_equal(got, ref, offset):
    """Frames [a, b) of the reference that are found unchanged in the stream at ``offset``."""
    n = len(ref) // 8
    a = 0
    while a < n and got[(offset + a) * 8:(offset + a + 1) * 8] != ref[a * 8:(a + 1) * 8]:
        a += 1
    b = n
    while b > a and got[(offset + b - 1) * 8:(offset + b) * 8] != ref[(b - 1) * 8:b * 8]:
        b -= 1
    return a, b, got[(offset + a) * 8:(offset + b) * 8] == ref[a * 8:b * 8]


def w_bits(lib, tmp, fmt, real=None, seconds=3.0):
    """Two tracks of one format; the I2S stream against an independent decode of the files."""
    sd = Path(card(tmp))
    refs, bits = [], 16
    if fmt == "real":
        shutil.copyfile(real, sd / "album" / "01.flac")
        refs.append(_ffmpeg_decode(sd / "album" / "01.flac"))
        bits = None
    else:
        bits = 24 if fmt == "flac24" else 16
        for i, name in enumerate(("01", "02")):
            frames = _noise(i + 1, int(44100 * seconds), bits)
            if fmt == "wav16":
                write_wav(str(sd / "album" / f"{name}.wav"), 44100, frames, 16)
                refs.append(b"".join(struct.pack("<2i", l << 16, r << 16) for l, r in frames))
            else:
                raw = sd / f"{name}.s32"
                raw.write_bytes(b"".join(struct.pack("<2i", l << (32 - bits), r << (32 - bits)) for l, r in frames))
                target = sd / "album" / f"{name}.flac"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s32le", "-ar", "44100", "-ac", "2", "-i", str(raw),
                                "-c:a", "flac", "-sample_fmt", "s32" if bits == 24 else "s16",
                                *(["-bits_per_raw_sample", "24"] if bits == 24 else []), str(target)], check=True)
                raw.unlink()
                refs.append(_ffmpeg_decode(target))
    fw, pn532, dac = make(lib, str(sd), TagField().add(Tag.ntag21x(UID)), dac=fmt == "wav16", keep=True)
    fw.setup(limit_ms=10_000)
    total = sum(len(r) for r in refs) // 8
    fw.run_until(total / 44.1 + 3000)
    got = bytes(fw.i2s_data)
    tracks, cursor = [], 0
    for ref in refs:
        probe_at = (len(ref) // 16) * 8
        pos = got.find(ref[probe_at:probe_at + 8 * 512], cursor * 8)
        if pos < 0 or pos % 8:
            tracks.append({"found": False, "frames": len(ref) // 8})
            continue
        offset = (pos - probe_at) // 8
        a, b, same = _range_equal(got, ref, offset)
        tracks.append({"found": True, "frames": len(ref) // 8, "offset": offset, "equal_from": a, "equal_to": b,
                       "equal": same})
        cursor = offset + len(ref) // 8
    out = {"tracks": tracks, "frames_written": fw.i2s_frames, "frames_expected": total, "gap_frames": fw.i2s_gap_frames,
           "underruns": fw.i2s_underruns, "rate": fw.i2s_sample_rate, "dropped": fw.i2s_frames_dropped,
           "segments": [(round(t / 1e6, 2), kind, n) for t, kind, n in fw.i2s_segments],
           "i2s": [(t / 1000, n, v) for t, n, v in fw.events if n in ("i2s_enabled", "i2s_frames_dropped")], "slot_bits": fw.i2s_slot_bits,
           "volume": fw.get_pref("evo", "vol", 21), "lines": fw.serial_lines,
           "philips": [v for _, n, v in fw.events if n == "i2s_philips"][-1:], "bits": bits}
    if dac is not None:
        out["dac"] = {"rate": dac.sample_rate, "bck": dac.bck_per_frame, "clock_errors": len(dac.clock_errors),
                      "frames": dac.frames_received, "events": [e.text for e in dac.events][:8]}
    return out


def _ffmpeg_decode(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a", "-f", "s32le", "-"],
                          check=True, capture_output=True).stdout


def w_standing(lib, tmp):
    """Record on a platter that does not turn, tag away from the antenna; a button is pressed at 20 s."""
    field = TagField()
    fw, pn532, _ = make(lib, card(tmp, {"01.wav": tone(RATE, 30, 440)}), field)
    spin = rotating(4.3, 0.1, phase_s=2.0)
    field.add(Tag.ntag21x(UID), lambda t: t > 8 and fw.pins.get(PIN_MOTOR_IN1) == 1 and spin(t))
    fw.inputs[PIN_VOL_DOWN] = lambda: not 20_000 <= fw.clock.now_ms < 20_100
    fw.setup(limit_ms=10_000)
    fw.run_until(30_000)
    return {"lines": fw.serial_lines, "motor": motor(fw), "frames": fw.i2s_frames,
            "motor_history": [(t / 1000, level) for t, level in fw.pin_history(PIN_MOTOR_IN1)],
            "volume": fw.get_pref("evo", "vol", 21)}


WORKERS = {name[2:]: fn for name, fn in list(globals().items()) if name.startswith("w_")}


# ----------------------------------------------------------------------- main
class Runner:
    def __init__(self, lib, jobs, real_flac):
        self.lib, self.jobs, self.real_flac = lib, jobs, real_flac
        self.results = []

    def run(self, name, *args):
        with tempfile.TemporaryDirectory() as tmp:
            command = [sys.executable, str(Path(__file__).resolve()), "--worker", name, "--lib", str(self.lib),
                       "--tmp", tmp, "--args", json.dumps(args)]
            done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        if done.returncode != 0:
            return {"crash": (done.stderr or done.stdout)[-800:]}
        return json.loads(done.stdout.strip().splitlines()[-1])

    def report(self, number, title, ok, detail):
        verdict = "PASS" if ok else ("FAIL" if ok is not None else "NOT CHECKED")
        self.results.append(ok)
        print(f"{number}. {verdict}  {title}\n      {detail}", flush=True)

    # each check returns nothing and calls report once
    def check_1(self):
        ok_run, no_card, no_reader = (self.run("start", k) for k in ("ok", "no_card", "no_reader"))
        ok = (ok_run.get("code") == EMU_OK and ok_run["lines"] == [READY] and ok_run["protocol_errors"] == 0
              and no_card.get("code") == EMU_STOPPED and "microSD" in no_card["lines"][0]
              and no_reader.get("code") == EMU_STOPPED and "PN532" in no_reader["lines"][0]
              and all(level == 0 for _, level in no_card["motor"] + no_reader["motor"]))
        self.report(1, "start-up", ok, f"ready after {ok_run.get('t_ms', 0):.0f} ms; without card: "
                    f"{no_card.get('lines', ['?'])[0]!r}; without reader: {no_reader.get('lines', ['?'])[0]!r} "
                    f"(after {len(no_reader.get('lines', []))} repeats in 10 s, motor never on)")

    def check_2(self):
        r = self.run("album")
        order = [line.split(" ", 2)[2].strip() for line in r.get("lines", []) if line.startswith("трек ")]
        ok = (r.get("during") == [1, 1] and r["after"] == [0, 0] and FINISHED in r["lines"]
              and order == ["/album/01 a.wav", "/album/02 b.wav", "/album/03 c.wav"])
        self.report(2, "known tag: motor on, tracks in name order, motor off", ok,
                    f"IN1/SLEEP while playing {r.get('during')}, after the album {r.get('after')}; order {order}; "
                    f"{r.get('frames')} of {r.get('expected_frames')} frames reached I2S, motor off at "
                    f"{r.get('stop_ms', 0) / 1000:.2f} s")

    def check_3(self):
        jobs = [(p, w, ph, 120.0, 119_000) for p in (2.4, 3.0, 3.6, 4.3) for w in (0.1, 0.2, 0.3, 0.4)
                for ph in (0.0, 0.71)]
        with ThreadPoolExecutor(self.jobs) as pool:
            runs = list(pool.map(lambda a: self.run("rotation", *a), jobs))
        removal = self.run("rotation", 2.4, 0.4, 0.0, 20.0, 40_000)
        if any("crash" in r for r in runs + [removal]):
            return self.report(3, "rotating tag", False, str([r for r in runs + [removal] if "crash" in r][0]))
        print("      period  window  false stops in 2 x 119 s  tag sightings per turn")
        worst, playing = 0, True
        for i in range(0, len(jobs), 2):
            period, window = jobs[i][0], jobs[i][1]
            stops = runs[i]["removed"] + runs[i + 1]["removed"]
            rate = (runs[i]["found"] + runs[i + 1]["found"]) / (2 * int(119 / period))
            worst = max(worst, stops)
            playing = playing and all(r["motor"] == [1, 1] and r["frames"] > 100 * RATE for r in runs[i:i + 2])
            print(f"      {period:4.1f} s  {window * 1000:3.0f} ms  {stops:12d}  {rate:20.2f}")
        stop_ms = removal["last_motor_change_ms"]
        removal_ok = (removal["removed"] == 1 and removal["motor"] == [0, 0]
                      and 19_200 + 12_000 <= stop_ms <= 19_600 + 12_000 + 400)
        self.report(3, "rotating tag: no false stop; removal stops after 12 s", worst == 0 and playing and removal_ok,
                    f"false stops in the worst cell: {worst}; still playing at 119 s in every run: {playing}; after "
                    f"removal the motor stopped at {stop_ms / 1000:.2f} s, last pass of the tag 19.20-19.60 s")

    def check_4(self):
        r = self.run("unknown")
        ok = r.get("file") == "04FFEEDDCCBBAA\r\n" and r["motor"] == [0, 0] and r["frames"] == 0
        self.report(4, "unknown tag is written down once", ok,
                    f"file content {r.get('file')!r} after {r.get('found')} sightings; motor: "
                    f"{[(round(t / 1e6, 2), level) for t, level in r.get('motor_history', [])]}")

    def check_5(self):
        r = self.run("field")
        ok = (r.get("pairs") and r["even"] and 80 <= r["min_gap"] and r["max_gap"] <= 90 and not r["rf_on"]
              and r["protocol_errors"] == 0)
        self.report(5, "field off after every poll, poll every 80 ms", bool(ok),
                    f"{r.get('polls')} polls, interval {r.get('min_gap', 0):.1f}-{r.get('max_gap', 0):.1f} ms, every "
                    f"poll followed by RFConfiguration 01 00: {r.get('pairs')}; field on {100 * r.get('duty', 0):.1f} % "
                    f"of the time (model timing of the chip)")

    def check_6(self):
        ok, details = True, []
        for kind, name in (("battery", "battery 3.40 V"), ("idle", "10 minutes idle")):
            r = self.run("sleep", kind)
            if "crash" in r:
                ok = False
                details.append(f"{name}: {r['crash']}")
                continue
            events = [tuple(e) for e in r["events"]]
            last = r["last_command"]
            wake = ("ext1_wakeup_mask", (1 << PIN_VOL_DOWN) | (1 << PIN_VOL_UP)) in events
            hold = ("gpio_hold_en", PIN_DAC_MUTE) in events and ("deep_sleep_hold", 1) in events
            good = (r["code"] == EMU_DEEP_SLEEP and r["mute_level"] == 0 and r["mute_ms"] < last[0]
                    and last[1] == 0x16 and last[2] == "80" and r["powered_down"] and wake and hold
                    and r["motor"] == [0, 0])
            ok = ok and good
            details.append(f"{name}: sleep at {r['t_sleep_ms'] / 1000:.1f} s ({r['lines'][-1]!r}), XSMT low "
                           f"{last[0] - r['mute_ms']:.0f} ms before PowerDown 16 80, response read: "
                           f"{r['reads_after_powerdown'] > 1}, reader asleep: {r['powered_down']}, mute pin held: "
                           f"{hold}, wake-up by both buttons: {wake}")
        self.report(6, "low battery / idle -> deep sleep, XSMT low and PowerDown first", ok, "\n      ".join(details))

    def check_7(self):
        formats = ["wav16"] + (["flac16", "flac24"] if shutil.which("ffmpeg") else [])
        ok, details = True, []
        for fmt in formats + (["real"] if self.real_flac and shutil.which("ffmpeg") else []):
            r = self.run("bits", fmt, self.real_flac if fmt == "real" else None)
            if "crash" in r:
                ok = False
                details.append(f"{fmt}: {r['crash']}")
                continue
            # zero frames inside a track would break the equality below, so they need no check of their own
            good = r["dropped"] == 0 and r["rate"] == 44100 and r["slot_bits"] == 32 and r["philips"] == [1]
            parts = [f"frames dropped at track changes: {r['dropped']}"]
            for i, t in enumerate(r["tracks"]):
                if not t["found"]:
                    good = False
                    parts.append(f"track {i + 1}: not found in the stream")
                    continue
                # Two deviations come from ESP32-audioI2S and are reported, not failed: the volume
                # ramp after power-on, and a WAV file losing as many bytes at its end as its header has.
                fade = t["equal_from"]
                lost = t["frames"] - t["equal_to"]
                exact = t["equal"] and (fade == 0 or (i == 0 and fade <= 44100)) and lost <= (11 if fmt == "wav16" else 0)
                good = good and exact
                parts.append(f"track {i + 1}: frames {fade}..{t['equal_to']} of {t['frames']} equal"
                             + (f", first {fade / 44.1:.0f} ms faded in by the library" if fade else "")
                             + (f", last {lost} frames not played" if lost else "")
                             + ("" if t["equal"] else ", DIFFERENCES inside"))
            if "dac" in r:
                d = r["dac"]
                good = good and d["clock_errors"] == 0 and d["bck"] == 64 and d["rate"] == 44100
                parts.append(f"DAC model: {d['rate']} Hz, BCK = {d['bck']} fs, clock errors {d['clock_errors']}")
            ok = ok and good
            details.append(f"{fmt}: " + "; ".join(parts))
        if not shutil.which("ffmpeg"):
            details.append("FLAC not checked: ffmpeg is not installed")
        self.report(7, "I2S stream at volume 21 equals the decoded file bit for bit", ok, "\n      ".join(details))

    def check_8(self):
        r = self.run("standing")
        lines = r.get("lines", [])
        ok = any(line.startswith("трек 1/1") for line in lines) and r["motor"] == [1, 1] and r["frames"] > 0
        self.report(8, "record on a standing platter is found", ok,
                    f"motor: {r.get('motor_history')}; volume left at {r.get('volume')}; log: {lines}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--sketch", default=os.environ.get("EMU_SKETCH"))
    parser.add_argument("--libdeps", default=os.environ.get("EMU_LIBDEPS"))
    parser.add_argument("--arduino-core", default=os.environ.get("EMU_ARDUINO_CORE"))
    parser.add_argument("--real-flac", default=os.environ.get("EMU_REAL_FLAC"), help="a FLAC file of your own to play")
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "native")
    parser.add_argument("--only", type=int, action="append")
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 2))
    parser.add_argument("--worker")
    parser.add_argument("--lib")
    parser.add_argument("--tmp")
    parser.add_argument("--args", default="[]")
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(WORKERS[args.worker](args.lib, args.tmp, *json.loads(args.args)), ensure_ascii=False))
        return 0
    if not (args.sketch and args.libdeps and args.arduino_core):
        parser.error("--sketch, --libdeps and --arduino-core are required (or EMU_SKETCH, EMU_LIBDEPS, EMU_ARDUINO_CORE)")
    import build
    cxx = build.find_compiler()
    if not cxx:
        raise SystemExit("no C++ compiler: pip install ziglang")
    lib = build.build(Path(args.sketch), Path(args.libdeps), Path(args.arduino_core), args.out, cxx)
    runner = Runner(lib, args.jobs, args.real_flac)
    for number in range(1, 9):
        if not args.only or number in args.only:
            getattr(runner, f"check_{number}")()
    passed = sum(1 for r in runner.results if r)
    print(f"{passed} of {len(runner.results)} checks passed (real C++ of the sketch and its libraries)")
    return 0 if all(runner.results) else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
