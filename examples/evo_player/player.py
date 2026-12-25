"""Python port of the control logic of an NFC record player sketch (ESP32-S3,
PN532 over I2C, PCM5102A over I2S, albums on a microSD card, a turntable motor).

Each tag UID is mapped to a folder in ``/albums.csv`` ("UID;folder").  A tag on
the platter starts its album; when the tag has not been seen for
``TAG_LOST_MS`` the player stops.  The port keeps the order of bus operations
and all timing constants of the sketch, so the emulated chips see what the real
ones would see from this logic.  The C++ itself is not executed.
"""

from __future__ import annotations

from typing import List

from nfc_audio_emu.host import HIGH, LOW, AdafruitPn532, AudioI2s, Board
from nfc_audio_emu.host.adafruit_pn532 import (COMMAND_POWERDOWN, COMMAND_RFCONFIGURATION,
                                               PN532_MIFARE_ISO14443A)

PIN_NFC_IRQ = 8
PIN_MOTOR_IN1, PIN_MOTOR_SLEEP = 15, 16
PIN_VOL_DOWN, PIN_VOL_UP = 17, 18
PIN_DAC_MUTE = 4

AUDIO_EXTENSIONS = (".flac", ".mp3", ".wav")


class FatalError(Exception):
    """The sketch would loop for ever printing this message."""


class EvoPlayer:
    TAG_LOST_MS = 12000        # the tag passes the antenna once per turn: wait several turns
    NFC_POLL_MS = 80           # shorter than the shortest pass of the tag over the antenna
    NFC_READ_TIMEOUT_MS = 100
    NFC_FIELD_SAVE = True      # switch the RF field off between polls
    SEARCH_SPIN_MS = 5000      # one full turn of the slowest platter; 0 = never spin to look for a tag
    RESUME_MS = 120000         # same record back within this time: go on with the same track; 0 = off
    READ_POWERDOWN_RESPONSE = True
    IDLE_SLEEP_MS = 10 * 60 * 1000
    BATTERY_EMPTY_V = 3.50

    def __init__(self, board: Board, nfc: AdafruitPn532, audio: AudioI2s) -> None:
        self.board, self.nfc, self.audio = board, nfc, audio
        self.tracks: List[str] = []
        self.track_index = -1
        self.current_uid = ""
        self.last_seen_ms = 0
        self.volume = 21
        self.track_ended = False
        self._last_poll = self._last_button = self._last_battery = self._last_active = 0
        self.polls = 0
        self.polls_found = 0
        self.searching = False
        self._search_until = 0
        self._resume_uid = ""
        self._resume_track = 0
        self._resume_ms = 0
        self._last_unknown = ""

    @classmethod
    def first_version(cls, *args) -> "EvoPlayer":
        """The logic as it was before the fixes, for comparison runs."""
        player = cls(*args)
        player.NFC_POLL_MS, player.NFC_READ_TIMEOUT_MS = 250, 60
        player.SEARCH_SPIN_MS = player.RESUME_MS = 0
        player.READ_POWERDOWN_RESPONSE = False
        return player

    # ---- helpers of the sketch ----
    def rf_field_off(self) -> None:
        self.nfc.send_command_check_ack(bytes([COMMAND_RFCONFIGURATION, 0x01, 0x00]), 50)

    def read_tag(self) -> str:
        """One InListPassiveTarget; the answer is read and checked here, so a
        damaged length byte cannot run past the buffer.  Returns the UID or ""."""
        if not self.nfc.send_command_check_ack(bytes([0x4A, 1, PN532_MIFARE_ISO14443A]), self.NFC_READ_TIMEOUT_MS):
            return ""
        r = self.nfc.read_data(24)
        if r[5] != 0xD5 or r[6] != 0x4B or r[7] != 1:
            return ""
        length = r[12]
        if length not in (4, 7, 10):
            return ""
        return r[13:13 + length].hex().upper()

    def start_search(self) -> None:
        """Turn the platter for one revolution so a tag lying away from the antenna comes round."""
        if not self.SEARCH_SPIN_MS:
            return
        self.current_uid = ""
        self.searching = True
        self._search_until = self.board.millis() + self.SEARCH_SPIN_MS
        self.motor(True)

    def dac_mute(self, mute: bool) -> None:
        self.board.digital_write(PIN_DAC_MUTE, LOW if mute else HIGH)

    def motor(self, on: bool) -> None:
        self.board.digital_write(PIN_MOTOR_IN1, HIGH if on else LOW)
        self.board.digital_write(PIN_MOTOR_SLEEP, HIGH if on else LOW)

    @property
    def motor_on(self) -> bool:
        return self.board.pins.get(PIN_MOTOR_IN1) == HIGH and self.board.pins.get(PIN_MOTOR_SLEEP) == HIGH

    def folder_for_uid(self, uid: str) -> str:
        table = self.board.files.get("/albums.csv")
        if table is None:
            return ""
        for line in table.decode("utf-8", "replace").split("\n"):
            line = line.strip()
            sep = line.find(";")
            if sep > 0 and line[:sep].upper() == uid.upper():
                return line[sep + 1:].strip()
        return ""

    def remember_unknown(self, uid: str) -> None:
        self.board.append_line("/unknown_tags.txt", uid)

    def load_album(self, folder: str) -> bool:
        names = self.board.list_dir(folder) or []
        self.tracks = sorted(f"{folder}/{name}" for name in names if name.lower().endswith(AUDIO_EXTENSIONS))
        return bool(self.tracks)

    def play_track(self, index: int) -> None:
        self.track_index = index
        self.track_ended = False
        ok = self.audio.connect_to_fs(self.tracks[index])
        self.board.println(f"track {index + 1}/{len(self.tracks)} {self.tracks[index]}{'' if ok else ' DID NOT OPEN'}")
        if not ok:
            self.track_ended = True

    def stop_all(self) -> None:
        self.audio.stop_song()
        self.motor(False)
        self.tracks = []
        self.track_index = -1
        self.current_uid = ""

    def set_volume(self, volume: int) -> None:
        self.volume = max(0, min(21, volume))
        self.audio.set_volume(self.volume)
        self.board.prefs["vol"] = self.volume

    def sleep_now(self, why: str) -> None:
        self.board.println(f"sleep: {why}")
        self.stop_all()
        self.dac_mute(True)
        self.board.delay(150)
        if self.nfc.send_command_check_ack(bytes([COMMAND_POWERDOWN, 0x80]), 50) and self.READ_POWERDOWN_RESPONSE:
            self.nfc.read_data(10)             # the reader goes to sleep only after the answer is taken
        self.board.deep_sleep(why)

    # ---- setup() ----
    def setup(self) -> None:
        board = self.board
        self.dac_mute(True)
        self.motor(False)
        self.volume = board.prefs.get("vol", 21)
        if not board.sd_present:
            raise FatalError("microSD card cannot be read")
        self.nfc.begin()
        ok = False
        for _ in range(4):
            ok = self.nfc.get_firmware_version() != 0
            if ok:
                break
            board.delay(100)
        if not ok:
            raise FatalError("PN532 does not answer")
        self.nfc.sam_config()
        self.nfc.set_passive_activation_retries(0x02)
        self.audio.on_eof = self._on_eof
        self.audio.set_volume(self.volume)
        self.dac_mute(False)
        board.println("ready: put a record on")
        self.start_search()

    def _on_eof(self) -> None:
        self.track_ended = True

    # ---- loop() ----
    def loop(self) -> None:
        board = self.board
        now = board.millis()

        if now - self._last_poll >= self.NFC_POLL_MS:
            self._last_poll = now
            self.polls += 1
            u = self.read_tag()
            if self.NFC_FIELD_SAVE:
                self.rf_field_off()
            if u:
                self.polls_found += 1
                self.last_seen_ms = board.millis()
                if u != self.current_uid:              # a new record
                    self.stop_all()
                    self.searching = False
                    folder = self.folder_for_uid(u)
                    if folder and self.load_album(folder):
                        self.current_uid = u
                        self.motor(True)
                        resume = (self.RESUME_MS and u == self._resume_uid
                                  and board.millis() - self._resume_ms < self.RESUME_MS
                                  and self._resume_track < len(self.tracks))
                        self.play_track(self._resume_track if resume else 0)
                        self._resume_uid = ""
                    else:
                        board.println(f"tag {u} is not bound to an album")
                        if u != self._last_unknown:
                            self.remember_unknown(u)
                            self._last_unknown = u
                        self.current_uid = u

        if self.searching and board.millis() > self._search_until:
            self.searching = False
            if self.track_index < 0:
                self.motor(False)

        if self.current_uid and board.millis() - self.last_seen_ms > self.TAG_LOST_MS:
            board.println("record removed")
            if self.track_index >= 0:                  # remember where we were in case it comes back
                self._resume_uid, self._resume_track, self._resume_ms = self.current_uid, self.track_index, board.millis()
            self.stop_all()

        if self.track_ended and self.track_index >= 0:
            if self.track_index + 1 < len(self.tracks):
                self.play_track(self.track_index + 1)
            else:
                board.println("album finished")
                self.track_index = -1
                self.track_ended = False
                self._resume_uid = ""
                self.motor(False)

        if now - self._last_button >= 150:
            up, down = board.digital_read(PIN_VOL_UP) == LOW, board.digital_read(PIN_VOL_DOWN) == LOW
            if up or down:
                self._last_button = self._last_active = now
                if self.track_index < 0 and self.SEARCH_SPIN_MS:
                    if not self.searching:             # nothing plays: a button looks for a record
                        self.start_search()
                else:
                    self.set_volume(self.volume + (1 if up else -1))

        if now - self._last_battery >= 30000:
            self._last_battery = now
            volts = board.battery_mv / 1000.0
            if 2.5 < volts < self.BATTERY_EMPTY_V:
                self.sleep_now("battery low")
        if self.track_index >= 0:
            self._last_active = now
        if now - self._last_active > self.IDLE_SLEEP_MS:
            self.sleep_now("idle")
        board.delay(5)

    def run_until(self, t_ms: float) -> None:
        while self.board.clock.now_ms < t_ms:
            self.loop()
