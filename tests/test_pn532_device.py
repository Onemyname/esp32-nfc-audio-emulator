import unittest

import context  # noqa: F401
from nfc_audio_emu import SimClock
from nfc_audio_emu.host import AdafruitPn532, Board
from nfc_audio_emu.pn532 import (ACK_FRAME, NACK_FRAME, SYNTAX_ERROR_FRAME, I2C_ADDRESS, Pn532, Pn532Timing,
                                 Tag, TagField, build_command, interval, parse_frame, rotating)

H = bytes.fromhex
NTAG = Tag.ntag21x("04A2B3C4D5E680")
CLASSIC = Tag.mifare_classic_1k("DEADBEEF")


def make(field=None, timing=None):
    board = Board()
    chip = Pn532(board.clock, field, timing)
    board.i2c.attach(chip)
    return board, chip, AdafruitPn532(board)


class RawExchange(unittest.TestCase):
    """Talks to the chip model with hand-made I2C transactions."""

    def setUp(self):
        self.clock = SimClock()
        self.chip = Pn532(self.clock, TagField().add(NTAG))

    def command(self, payload):
        self.assertTrue(self.chip.i2c_write(I2C_ADDRESS, build_command(H(payload))))

    def read_frame(self, count=32):
        data = self.chip.i2c_read(I2C_ADDRESS, count + 1)
        self.assertEqual(data[0], 0x01, "status byte says busy")
        return data[1:]

    def test_recorded_get_firmware_version_exchange(self):
        """The whole exchange byte for byte, as the bus would show it."""
        self.command("02")
        self.assertEqual(self.chip.i2c_read(I2C_ADDRESS, 1), b"\x00")      # too early: busy
        self.clock.advance_ms(1)
        self.assertEqual(self.chip.i2c_read(I2C_ADDRESS, 1), b"\x01")
        self.assertEqual(self.chip.i2c_read(I2C_ADDRESS, 7), b"\x01" + ACK_FRAME)
        self.clock.advance_ms(2)
        self.assertEqual(self.chip.i2c_read(I2C_ADDRESS, 14), H("01 0000FF06FAD50332010607E800"))
        self.assertEqual([(t.direction, t.data.hex()) for t in self.chip.transcript], [
            ("W", "0000ff02fed4022a00"),
            ("R", "00"),
            ("R", "01"),
            ("R", "010000ff00ff00"),
            ("R", "010000ff06fad50332010607e800"),
        ])

    def test_status_poll_does_not_take_the_frame(self):
        self.command("02")
        self.clock.advance_ms(1)
        for _ in range(3):
            self.assertEqual(self.chip.i2c_read(I2C_ADDRESS, 1), b"\x01")
        self.assertEqual(self.read_frame(6), ACK_FRAME)

    def test_irq_line_follows_frame_ready(self):
        self.assertTrue(self.chip.irq)
        self.command("02")
        self.assertTrue(self.chip.irq)
        self.clock.advance_ms(1)
        self.assertFalse(self.chip.irq)             # ACK waits
        self.read_frame(6)
        self.assertTrue(self.chip.irq)              # response not ready yet
        self.clock.advance_ms(2)
        self.assertFalse(self.chip.irq)
        self.read_frame()
        self.assertTrue(self.chip.irq)

    def test_other_address_is_not_acknowledged(self):
        self.assertFalse(self.chip.i2c_write(0x3C, build_command(H("02"))))
        self.assertIsNone(self.chip.i2c_read(0x3C, 1))

    def test_bad_checksum_gets_no_ack(self):
        raw = bytearray(build_command(H("02")))
        raw[-2] ^= 0xFF
        self.chip.i2c_write(I2C_ADDRESS, bytes(raw))
        self.clock.advance_ms(50)
        self.assertEqual(self.chip.i2c_read(I2C_ADDRESS, 1), b"\x00")
        self.assertEqual(self.chip.stats.protocol_errors, 1)

    def test_unknown_command_gets_ack_then_error_frame(self):
        self.command("60 01 01 00")                 # InAutoPoll: not in the model
        self.clock.advance_ms(1)
        self.assertEqual(self.read_frame(6), ACK_FRAME)
        self.clock.advance_ms(2)
        self.assertEqual(self.read_frame(8), SYNTAX_ERROR_FRAME)
        self.assertEqual(self.chip.stats.unknown_commands, 1)

    def test_malformed_parameters_get_error_frame(self):
        for payload in ("14", "14 07", "32 05 FF", "32 77 00", "4A 03 00", "16"):
            self.command(payload)
            self.clock.advance_ms(1)
            self.read_frame(6)
            self.clock.advance_ms(2)
            self.assertEqual(self.read_frame(8), SYNTAX_ERROR_FRAME, payload)

    def test_new_command_drops_the_running_one(self):
        self.command("4A 01 00")
        self.clock.advance_ms(1)
        self.read_frame(6)
        self.command("02")                           # before the target answer was read
        self.clock.advance_ms(1)
        self.assertEqual(self.read_frame(6), ACK_FRAME)
        self.clock.advance_ms(2)
        self.assertEqual(parse_frame(self.read_frame()).data[0], 0x03)
        self.assertEqual(self.chip.stats.aborted_commands, 1)

    def test_host_ack_aborts_and_nack_repeats(self):
        self.command("02")
        self.clock.advance_ms(1)
        self.read_frame(6)
        self.clock.advance_ms(2)
        first = self.read_frame(13)
        self.chip.i2c_write(I2C_ADDRESS, NACK_FRAME)
        self.assertEqual(self.read_frame(13), first)
        self.command("4A 01 00")
        self.chip.i2c_write(I2C_ADDRESS, ACK_FRAME)  # abort
        self.clock.advance_ms(100)
        self.assertEqual(self.chip.i2c_read(I2C_ADDRESS, 1), b"\x00")

    def test_sam_configuration_can_release_irq(self):
        self.command("14 01 14 00")
        self.clock.advance_ms(1)
        self.assertTrue(self.chip.irq)               # frame waits, but the pin is not driven
        self.assertEqual(self.chip.i2c_read(I2C_ADDRESS, 1), b"\x01")

    def test_two_targets(self):
        self.chip.field.add(CLASSIC)
        self.command("4A 02 00")
        self.clock.advance_ms(30)
        self.read_frame(6)
        data = parse_frame(self.read_frame(40)).data
        self.assertEqual(data, H("4B 02  01 0044 00 07 04A2B3C4D5E680  02 0004 08 04 DEADBEEF"))


class ThroughDriver(unittest.TestCase):
    """The same chip model behind the host driver."""

    def test_firmware_version_and_sam(self):
        board, chip, nfc = make()
        nfc.begin()
        self.assertEqual(nfc.get_firmware_version(), 0x32010607)
        self.assertTrue(nfc.sam_config())
        self.assertEqual((chip.sam_mode, chip.sam_timeout, chip.irq_enabled), (1, 0x14, True))
        self.assertEqual(chip.stats.protocol_errors, 0)

    def test_uid_7_bytes(self):
        board, chip, nfc = make(TagField().add(NTAG))
        self.assertEqual(nfc.read_passive_target_id(timeout_ms=100), NTAG.uid)

    def test_uid_4_bytes(self):
        board, chip, nfc = make(TagField().add(CLASSIC))
        self.assertEqual(nfc.read_passive_target_id(timeout_ms=100), CLASSIC.uid)
        self.assertEqual((chip.last_targets[0].atqa, chip.last_targets[0].sak), (0x0004, 0x08))

    def test_max_retries_bounds_the_search(self):
        board, chip, nfc = make(timing=Pn532Timing(rf_settle_ms=5, attempt_ms=10))
        self.assertEqual(chip.max_retries_passive, 0xFF)
        self.assertTrue(nfc.set_passive_activation_retries(2))
        self.assertEqual(chip.max_retries_passive, 2)
        start = board.clock.now_ms
        self.assertIsNone(nfc.read_passive_target_id(timeout_ms=1000))
        self.assertEqual(chip.stats.activation_attempts, 3)
        self.assertLess(board.clock.now_ms - start, 60)

    def test_default_retries_wait_for_the_tag(self):
        board, chip, nfc = make(TagField().add(NTAG, interval(3.0)))
        uid = nfc.read_passive_target_id(timeout_ms=5000)
        self.assertEqual(uid, NTAG.uid)
        self.assertGreaterEqual(board.clock.now_s, 3.0)

    def test_driver_timeout_shorter_than_the_search(self):
        board, chip, nfc = make(TagField().add(NTAG), Pn532Timing(attempt_ms=80))
        self.assertIsNone(nfc.read_passive_target_id(timeout_ms=60))   # tag is there, answer comes too late
        self.assertEqual(nfc.get_firmware_version(), 0x32010607)       # and the chip recovers
        self.assertEqual(chip.stats.aborted_commands, 1)

    def test_rf_field_switching(self):
        board, chip, nfc = make(TagField().add(NTAG))
        self.assertFalse(chip.rf_on)
        nfc.read_passive_target_id(timeout_ms=100)
        self.assertTrue(chip.rf_on)                  # the search leaves the field on
        self.assertTrue(nfc.send_command_check_ack(H("32 01 00"), 50))
        self.assertFalse(chip.rf_on)
        on_time = chip.rf_on_time_us()
        board.delay(500)
        self.assertEqual(chip.rf_on_time_us(), on_time)
        self.assertEqual(nfc.read_passive_target_id(timeout_ms=100), NTAG.uid)   # field comes back by itself

    def test_rotating_tag_is_seen_only_inside_its_window(self):
        field = TagField().add(NTAG, rotating(period_s=2.4, window_s=0.6))
        board, chip, nfc = make(field)
        nfc.set_passive_activation_retries(2)
        seen = []
        while board.clock.now_s < 7.2:
            t = board.clock.now_s
            if nfc.read_passive_target_id(timeout_ms=60) is not None:
                seen.append(t % 2.4)
            board.delay(100)
        self.assertGreaterEqual(len(seen), 9)        # several hits in each of the three turns
        self.assertTrue(all(phase < 0.6 for phase in seen), seen)

    def test_power_down_and_wake_by_i2c(self):
        board, chip, nfc = make(TagField().add(NTAG))
        nfc.read_passive_target_id(timeout_ms=100)
        self.assertTrue(nfc.send_command_check_ack(H("16 80"), 50))
        self.assertEqual(parse_frame(nfc._read_data(10)).data, H("17 00"))
        board.delay(5)
        self.assertTrue(chip.irq)                    # sampling the pin lets the model move on
        self.assertTrue(chip.powered_down)
        self.assertFalse(chip.rf_on)
        board.delay(60_000)
        self.assertEqual(nfc.get_firmware_version(), 0x32010607)
        self.assertFalse(chip.powered_down)
        self.assertIn("wake-up by I2C address", [text for _, text in chip.stats.events])

    def test_power_down_waits_for_the_host_to_read_the_response(self):
        board, chip, nfc = make()
        self.assertTrue(nfc.send_command_check_ack(H("16 80"), 50))
        board.delay(1000)
        self.assertFalse(chip.irq)                   # the response is still waiting
        self.assertFalse(chip.powered_down)

    def test_power_down_by_timer_is_undone_by_status_polling(self):
        """With the other reading of the manual the device sleeps on its own,
        and the next status poll of the driver wakes it up again."""
        board, chip, nfc = make(timing=Pn532Timing(power_down_needs_read=False))
        nfc.send_command_check_ack(H("16 80"), 50)
        self.assertFalse(chip.powered_down)
        self.assertIn("power-down", [text for _, text in chip.stats.events])

    def test_power_down_without_i2c_wake_source_stays_deaf(self):
        board, chip, nfc = make()
        nfc.send_command_check_ack(H("16 20"), 50)   # wake on SPI only
        nfc._read_data(10)
        board.delay(5)
        self.assertTrue(chip.irq)
        self.assertEqual(nfc.get_firmware_version(), 0)
        self.assertTrue(chip.powered_down)
        chip.reset()
        self.assertEqual(nfc.get_firmware_version(), 0x32010607)


if __name__ == "__main__":
    unittest.main()
