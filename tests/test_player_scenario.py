"""End-to-end runs of the record player logic on both emulated chips."""

import unittest

import context  # noqa: F401
from nfc_audio_emu.host import DeepSleep
from nfc_audio_emu.pcm5102a import DacState
from nfc_audio_emu.pn532 import Pn532Timing, Tag, TagField, interval, rotating

from player import PIN_DAC_MUTE, PIN_MOTOR_IN1, PIN_VOL_DOWN, EvoPlayer
from rig import album_files, build_rig, tone

UID = "04A2B3C4D5E680"
RATE = 8000   # a low rate keeps the runs short; the rate itself is covered in test_pcm5102a


def lines(rig):
    return [line.split("] ", 1)[1] for line in rig.board.serial]


class TagOnPlaysOffStops(unittest.TestCase):
    def run_scenario(self, pins=False, seconds=30.0, **presence):
        self.track = tone(RATE, seconds, 440.0)
        field = TagField().add(Tag.ntag21x(UID), rotating(2.4, 0.6, start_s=1.0, stop_s=9.0, **presence))
        rig = build_rig(field, album_files(UID, "/album", {"01 a.wav": self.track}, RATE), pins=pins)
        rig.player.setup()
        return rig

    def test_full_cycle(self):
        rig = self.run_scenario()
        player, dac = rig.player, rig.dac

        player.run_until(900)                         # nothing on the platter yet: the search turn runs
        self.assertTrue(player.searching and player.motor_on)
        self.assertEqual(dac.frames_received, 0)
        self.assertIs(dac.state, DacState.STANDBY)

        player.run_until(2000)                        # the tag has passed the antenna
        self.assertTrue(player.motor_on)
        self.assertEqual(player.current_uid, UID)
        self.assertTrue(rig.audio.running)
        self.assertIs(dac.state, DacState.RUN)

        player.run_until(15000)                       # record gone at 9 s, still inside TAG_LOST_MS
        self.assertTrue(rig.audio.running)

        player.run_until(22000)
        self.assertFalse(rig.audio.running)
        self.assertFalse(player.motor_on)
        self.assertEqual(player.current_uid, "")
        self.assertIs(dac.state, DacState.STANDBY)
        self.assertEqual(lines(rig), ["ready: put a record on", "track 1/1 /album/01 a.wav", "record removed"])

        # the stop comes TAG_LOST_MS after the last pass of the tag (last window: 8.2-8.8 s)
        stopped_ms = rig.board.pin_history(PIN_MOTOR_IN1)[-1][0] / 1000
        self.assertTrue(8200 + 12000 <= stopped_ms <= 8800 + 12000 + 300, stopped_ms)

        # everything the DAC got is the beginning of the file, bit for bit, and nothing else
        self.assertEqual(dac.clock_errors, [])
        self.assertGreater(dac.frames_received, 18 * RATE)
        self.assertTrue(dac.compare(self.track[:dac.frames_received], bits=16))
        self.assertEqual(rig.pn532.stats.protocol_errors, 0)

    def test_same_run_with_edge_level_i2s(self):
        rig = self.run_scenario(pins=True, seconds=0.5)
        rig.player.run_until(3000)
        self.assertEqual(rig.dac.clock_errors, [])
        self.assertEqual((rig.dac.sample_rate, rig.dac.bck_per_frame), (RATE, 64))
        self.assertEqual(rig.dac.frames_received, len(self.track))
        self.assertTrue(rig.dac.compare(self.track, bits=16))
        self.assertIn("album finished", lines(rig))
        self.assertFalse(rig.player.motor_on)

    def test_dac_is_muted_until_setup_ends(self):
        rig = self.run_scenario()
        history = rig.board.pin_history(PIN_DAC_MUTE)
        self.assertEqual([level for _, level in history], [0, 1])
        self.assertTrue(rig.dac.xsmt)

    def test_field_is_off_between_polls(self):
        rig = self.run_scenario()
        rig.player.run_until(20000)
        duty = rig.pn532.rf_on_time_us() / rig.board.clock.now_us
        self.assertLess(duty, 0.6)
        self.assertFalse(rig.pn532.rf_on)

    def test_field_stays_on_without_field_save(self):
        rig = self.run_scenario()
        rig.player.NFC_FIELD_SAVE = False
        rig.player.run_until(5000)
        self.assertGreater(rig.pn532.rf_on_time_us() / rig.board.clock.now_us, 0.9)


class OtherPaths(unittest.TestCase):
    def test_album_tracks_play_in_name_order_without_gaps_in_data(self):
        a, b = tone(RATE, 0.4, 440.0), tone(RATE, 0.3, 880.0)
        files = album_files(UID, "/album", {"02 b.wav": b, "01 a.wav": a}, RATE)
        files["/album/cover.jpg"] = b"not audio"
        rig = build_rig(TagField().add(Tag.ntag21x(UID)), files)
        rig.player.setup()
        rig.player.run_until(3000)
        self.assertEqual(lines(rig)[1:], ["track 1/2 /album/01 a.wav", "track 2/2 /album/02 b.wav", "album finished"])
        self.assertTrue(rig.dac.compare(a + b, bits=16))
        self.assertEqual(rig.dac.frames_received, len(a) + len(b))
        self.assertFalse(rig.player.motor_on)
        self.assertEqual(rig.player.current_uid, UID)   # the record still lies there: no restart
        rig.player.run_until(6000)
        self.assertEqual(len(rig.audio.played), 2)

    def test_unknown_tag_is_written_down_once(self):
        other = Tag.mifare_classic_1k("DEADBEEF")
        files = album_files(UID, "/album", {"01 a.wav": tone(RATE, 0.2, 440.0)}, RATE)
        rig = build_rig(TagField().add(other, rotating(2.4, 0.6)), files)
        rig.player.setup()
        rig.player.run_until(8000)
        self.assertEqual(rig.board.files["/unknown_tags.txt"], b"DEADBEEF\r\n")
        self.assertFalse(rig.player.motor_on)
        self.assertEqual(rig.dac.frames_received, 0)

    def test_swapping_records_switches_the_album(self):
        first, second = tone(RATE, 20, 440.0), tone(RATE, 20, 660.0)
        files = album_files(UID, "/one", {"01.wav": first}, RATE)
        files.update(album_files("04112233445566", "/two", {"01.wav": second}, RATE))
        files["/albums.csv"] = f"{UID};/one\n04112233445566;/two\n".encode()
        field = (TagField().add(Tag.ntag21x(UID), interval(0.0, 3.0))
                 .add(Tag.ntag21x("04112233445566"), interval(4.0)))
        rig = build_rig(field, files)
        rig.player.setup()
        rig.player.run_until(6000)
        self.assertEqual(rig.player.current_uid, "04112233445566")
        self.assertEqual([path for path, _ in rig.audio.played], ["/one/01.wav", "/two/01.wav"])
        sent_first = rig.audio.played[0][1]
        self.assertTrue(rig.dac.compare(first[:sent_first] + second[:rig.dac.frames_received - sent_first], bits=16))

    def test_volume_button_while_playing_and_saved_volume(self):
        files = album_files(UID, "/album", {"01 a.wav": tone(RATE, 10, 440.0)}, RATE)
        rig = build_rig(TagField().add(Tag.ntag21x(UID)), files)
        rig.board.prefs["vol"] = 10
        rig.board.inputs[PIN_VOL_DOWN] = lambda: not 1000 <= rig.board.clock.now_ms < 1400
        rig.player.setup()
        rig.player.run_until(3000)
        self.assertIn(rig.player.volume, (7, 8))        # one step per 150 ms while held
        self.assertEqual(rig.board.prefs["vol"], rig.player.volume)

    def test_search_turn_at_start_and_on_a_button(self):
        """A record put on a standing platter with its tag away from the antenna
        is found by one search turn."""
        files = album_files(UID, "/album", {"01 a.wav": tone(RATE, 30, 440.0)}, RATE)
        # the tag passes the antenna only while the motor runs
        rig = build_rig(TagField(), files)
        turning = lambda t: rig.player.motor_on and rotating(4.3, 0.1, phase_s=2.0)(t)
        present = {"on": False}
        rig.pn532.field.add(Tag.ntag21x(UID), lambda t: present["on"] and turning(t))
        rig.board.inputs[PIN_VOL_DOWN] = lambda: not 20_000 <= rig.board.clock.now_ms < 20_100
        rig.player.setup()
        self.assertTrue(rig.player.motor_on)            # search turn after power-up
        rig.player.run_until(6000)
        self.assertFalse(rig.player.motor_on)           # nothing found: platter stands again
        present["on"] = True                            # record put on, tag not over the antenna
        rig.player.run_until(19_000)
        self.assertEqual(rig.player.current_uid, "")
        rig.player.run_until(26_000)                    # button at 20 s starts a search turn
        self.assertEqual(rig.player.current_uid, UID)
        self.assertTrue(rig.audio.running)
        self.assertEqual(rig.board.prefs.get("vol"), None)   # the press did not change the volume

    def test_record_coming_back_goes_on_with_the_same_track(self):
        a, b = tone(RATE, 3, 440.0), tone(RATE, 60, 880.0)
        files = album_files(UID, "/album", {"01 a.wav": a, "02 b.wav": b}, RATE)
        field = TagField().add(Tag.ntag21x(UID), lambda t: t < 5 or t > 30)
        rig = build_rig(field, files)
        rig.player.setup()
        rig.player.run_until(35_000)
        self.assertEqual(lines(rig)[1:], ["track 1/2 /album/01 a.wav", "track 2/2 /album/02 b.wav",
                                          "record removed", "track 2/2 /album/02 b.wav"])

    def test_longer_read_time_out_tolerates_a_slow_reader(self):
        """What-if: one activation attempt takes 80 ms."""
        files = album_files(UID, "/album", {"01 a.wav": tone(RATE, 1, 440.0)}, RATE)
        for first_version, found in ((True, False), (False, True)):
            rig = build_rig(TagField().add(Tag.ntag21x(UID)), files, timing=Pn532Timing(attempt_ms=80),
                            first_version=first_version)
            rig.player.setup()
            rig.player.run_until(3000)
            self.assertEqual(rig.player.polls_found > 0, found, f"first_version={first_version}")

    def test_low_battery_goes_to_sleep_and_mutes_first(self):
        files = album_files(UID, "/album", {"01 a.wav": tone(RATE, 60, 440.0)}, RATE)
        rig = build_rig(TagField().add(Tag.ntag21x(UID)), files)
        rig.board.battery_mv = 3400
        rig.player.setup()
        with self.assertRaises(DeepSleep):
            rig.player.run_until(40000)
        self.assertEqual(rig.board.sleep_reason, "battery low")
        self.assertFalse(rig.player.motor_on)
        self.assertFalse(rig.dac.xsmt)
        self.assertFalse(rig.dac.output_enabled)

    def idle_sleep(self, **kwargs):
        rig = build_rig(TagField(), {}, **kwargs)
        rig.player.IDLE_SLEEP_MS = 8000
        rig.player.setup()
        with self.assertRaises(DeepSleep):
            rig.player.run_until(20000)
        self.assertEqual(rig.board.sleep_reason, "idle")
        rig.board.delay(100)
        _ = rig.pn532.irq                              # sampling the pin lets the model move on
        return rig

    def test_reader_sleeps_after_power_down_when_the_answer_is_read(self):
        rig = self.idle_sleep()
        self.assertTrue(rig.pn532.powered_down)
        self.assertFalse(rig.pn532.rf_on)

    def test_first_version_left_the_reader_awake(self):
        """PowerDown without reading the response: awake in both readings of
        the manual that the model offers.  Model behaviour, not a measurement."""
        for needs_read in (True, False):
            rig = self.idle_sleep(first_version=True, timing=Pn532Timing(power_down_needs_read=needs_read))
            self.assertFalse(rig.pn532.powered_down, f"power_down_needs_read={needs_read}")


if __name__ == "__main__":
    unittest.main()
