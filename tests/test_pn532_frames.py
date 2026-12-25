import unittest

import context  # noqa: F401
from nfc_audio_emu.pn532 import (ACK_FRAME, NACK_FRAME, SYNTAX_ERROR_FRAME, FrameError, FrameKind,
                                 build_command, build_frame, build_response, checksum, parse_frame)

H = bytes.fromhex


class KnownFrames(unittest.TestCase):
    """Frames that can be worked out by hand from the frame layout."""

    def test_get_firmware_version_command(self):
        self.assertEqual(build_command(H("02")), H("0000FF02FED4022A00"))

    def test_get_firmware_version_response(self):
        self.assertEqual(build_response(H("0332010607")), H("0000FF06FAD50332010607E800"))

    def test_sam_configuration_command(self):
        self.assertEqual(build_command(H("14011401")), H("0000FF05FBD4140114010200"))

    def test_in_list_passive_target_command(self):
        self.assertEqual(build_command(H("4A0100")), H("0000FF04FCD44A0100E100"))

    def test_checksum(self):
        self.assertEqual(checksum(H("D402")), 0x2A)
        self.assertEqual(checksum(b""), 0)


class Parsing(unittest.TestCase):
    def test_round_trip(self):
        for size in (1, 2, 17, 254):
            data = bytes((i * 7) & 0xFF for i in range(size))
            frame = parse_frame(build_command(data))
            self.assertEqual((frame.kind, frame.tfi, frame.data), (FrameKind.INFORMATION, 0xD4, data))
            self.assertFalse(frame.extended)

    def test_extended_round_trip(self):
        data = bytes(range(256)) + bytes(44)
        raw = build_frame(0xD4, data)
        self.assertEqual(raw[3:5], b"\xFF\xFF")
        frame = parse_frame(raw)
        self.assertTrue(frame.extended)
        self.assertEqual(frame.data, data)

    def test_special_frames(self):
        self.assertIs(parse_frame(ACK_FRAME).kind, FrameKind.ACK)
        self.assertIs(parse_frame(NACK_FRAME).kind, FrameKind.NACK)
        self.assertIs(parse_frame(SYNTAX_ERROR_FRAME).kind, FrameKind.ERROR)

    def test_extra_leading_zeros_and_missing_postamble(self):
        raw = b"\x00\x00" + build_command(H("02"))[:-1]
        self.assertEqual(parse_frame(raw).data, H("02"))

    def test_bad_length_checksum(self):
        raw = bytearray(build_command(H("02")))
        raw[4] ^= 0x01
        with self.assertRaisesRegex(FrameError, "LCS"):
            parse_frame(bytes(raw))

    def test_bad_data_checksum(self):
        raw = bytearray(build_command(H("4A0100")))
        raw[-2] ^= 0x80
        with self.assertRaisesRegex(FrameError, "DCS"):
            parse_frame(bytes(raw))

    def test_truncated_and_garbage(self):
        for raw in (b"", H("0000FF"), H("0000FF04FCD44A"), H("AA0000FF02FED4022A00"), H("0000FF02FE99026500")):
            with self.assertRaises(FrameError):
                parse_frame(raw)


if __name__ == "__main__":
    unittest.main()
