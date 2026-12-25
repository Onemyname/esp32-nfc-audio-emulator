import io
import random
import unittest

import context  # noqa: F401
from nfc_audio_emu.pcm5102a import DacState, I2sTransmitter, Pcm5102a, Pcm5102aConfig
from nfc_audio_emu.wav import read_wav, wav_bytes


def noise(count, bits=16, seed=1):
    rng = random.Random(seed)
    lo, hi = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    edge = [(hi, lo), (lo, hi), (-1, 0), (0, -1), (1, -2)]       # corner values first
    return edge + [(rng.randint(lo, hi), rng.randint(lo, hi)) for _ in range(count - len(edge))]


def texts(dac):
    return [event.text for event in dac.events]


class PinLevel(unittest.TestCase):
    def test_16_bit_samples_in_32_bit_slots_are_bit_exact(self):
        dac, frames = Pcm5102a(), noise(600)
        I2sTransmitter(dac, 44100).send(frames, 0)
        self.assertEqual(dac.clock_errors, [])
        self.assertEqual((dac.sample_rate, dac.bck_per_frame, dac.slot_bits), (44100, 64, 32))
        self.assertAlmostEqual(dac.measured_sample_rate, 44100, delta=5)
        self.assertEqual(dac.frames_received, len(frames))
        self.assertTrue(dac.compare(frames, bits=16))
        self.assertFalse(dac.low_bits_used(16))
        self.assertIs(dac.state, DacState.RUN)

    def test_32_bit_samples(self):
        dac, frames = Pcm5102a(), noise(300, bits=32)
        I2sTransmitter(dac, 48000, data_bits=32).send(frames, 0)
        self.assertTrue(dac.compare(frames, bits=32))
        self.assertTrue(dac.low_bits_used(16))
        self.assertFalse(dac.compare(frames, bits=16))

    def test_24_bit_samples_in_32_bit_slots(self):
        dac, frames = Pcm5102a(), noise(300, bits=24)
        I2sTransmitter(dac, 44100, data_bits=24).send(frames, 0)
        self.assertTrue(dac.compare(frames, bits=24))
        self.assertFalse(dac.low_bits_used(24))
        self.assertTrue(dac.low_bits_used(16))
        buffer = io.BytesIO()
        dac.write_wav(buffer, bits=24)
        self.assertEqual(buffer.getvalue(), wav_bytes(44100, frames, 24))

    def test_16_bit_slots_give_bck_32_fs(self):
        dac, frames = Pcm5102a(), noise(300)
        I2sTransmitter(dac, 48000, slot_bits=16).send(frames, 0)
        self.assertEqual((dac.bck_per_frame, dac.clock_errors), (32, []))
        self.assertTrue(dac.compare(frames, bits=16))

    def test_every_supported_rate_locks(self):
        for rate in (8000, 16000, 32000, 44100, 48000, 88200, 96000, 176400, 192000, 384000):
            dac = Pcm5102a()
            I2sTransmitter(dac, rate).send(noise(20), 0)
            self.assertEqual((dac.sample_rate, dac.clock_errors, dac.state), (rate, [], DacState.RUN), rate)

    def test_unsupported_rate_keeps_the_output_off(self):
        dac = Pcm5102a()
        I2sTransmitter(dac, 37000).send(noise(50), 0)
        self.assertIn("sample rate 37000 Hz is not a supported rate", dac.clock_errors)
        self.assertIs(dac.state, DacState.STANDBY)
        self.assertEqual(dac.audible_ranges(), [])

    def test_wrong_bck_ratio_is_reported(self):
        dac = Pcm5102a()
        I2sTransmitter(dac, 44100, slot_bits=24).send(noise(50), 0)
        self.assertEqual(len(dac.clock_errors), 1)
        self.assertIn("BCK/LRCK ratio 48", dac.clock_errors[0])
        self.assertIs(dac.state, DacState.STANDBY)

    def test_left_justified_data_is_not_bit_exact(self):
        """A transmitter in the wrong format: the DAC cannot notice, the comparison does."""
        dac, frames = Pcm5102a(), noise(200)
        I2sTransmitter(dac, 44100, philips=False).send(frames, 0)
        self.assertEqual(dac.clock_errors, [])
        result = dac.compare(frames[:dac.frames_received], bits=16)
        self.assertFalse(result)

    def test_frame_level_shortcut_equals_pin_level(self):
        frames = noise(400)
        by_pins, by_frames = Pcm5102a(), Pcm5102a()
        I2sTransmitter(by_pins, 44100, pins=True).send(frames, 0)
        I2sTransmitter(by_frames, 44100, pins=False).send(frames, 0)
        self.assertEqual(by_pins.received(), by_frames.received())
        self.assertEqual(by_pins.output(), by_frames.output())
        self.assertEqual(texts(by_pins), texts(by_frames))


class MuteAndStandby(unittest.TestCase):
    def setUp(self):
        self.cfg = Pcm5102aConfig()
        self.frames = [(1000 + i, -1000 - i) for i in range(1000)]

    def test_output_opens_after_lock_with_a_ramp(self):
        dac = Pcm5102a()
        I2sTransmitter(dac, 48000, pins=False).send(self.frames, 0)
        out = dac.output(bits=16)
        lock, ramp = self.cfg.lock_frames, self.cfg.soft_ramp_frames
        self.assertTrue(all(frame == (0, 0) for frame in out[:lock - 1]))
        self.assertEqual(out[lock - 1 + ramp:], self.frames[lock - 1 + ramp:])    # full scale after the ramp
        self.assertLess(abs(out[lock + 10][0]), abs(self.frames[lock + 10][0]))   # inside the ramp
        self.assertEqual(dac.received(bits=16), self.frames)                      # the input is not touched

    def test_xsmt_low_from_the_start_keeps_silence(self):
        dac = Pcm5102a(xsmt=False)
        I2sTransmitter(dac, 48000, pins=False).send(self.frames, 0)
        self.assertIs(dac.state, DacState.MUTE)
        self.assertFalse(dac.output_enabled)
        self.assertTrue(all(frame == (0, 0) for frame in dac.output()))
        self.assertTrue(dac.compare(self.frames, bits=16))

    def test_xsmt_soft_mute_and_unmute(self):
        dac = Pcm5102a()
        tx = I2sTransmitter(dac, 48000, pins=False)
        t = tx.send(self.frames[:400], 0)
        dac.set_xsmt(False, t)
        t = tx.send(self.frames[400:700], t)
        self.assertIs(dac.state, DacState.MUTE)
        dac.set_xsmt(True, t)
        tx.send(self.frames[700:], t)
        self.assertIs(dac.state, DacState.RUN)
        ramp = self.cfg.soft_ramp_frames
        out = dac.output(bits=16)
        self.assertNotEqual(out[400], (0, 0))                     # still fading
        self.assertEqual(out[400 + ramp - 1:700], [(0, 0)] * (300 - ramp + 1))
        self.assertEqual(out[700 + ramp:], self.frames[700 + ramp:])
        self.assertEqual(dac.audible_ranges(), [(3, 400 + ramp - 1), (700, 1000)])

    def test_stopped_clocks_mean_standby_and_relock(self):
        dac = Pcm5102a()
        tx = I2sTransmitter(dac, 44100)
        t = tx.send(self.frames[:100], 0)
        dac.advance(t + 500_000)
        self.assertIs(dac.state, DacState.RUN)                    # shorter than the halt time-out
        dac.advance(t + 5_000_000)
        self.assertIs(dac.state, DacState.STANDBY)
        tx.stop()
        tx.send(self.frames[100:200], t + 50_000_000)
        self.assertIs(dac.state, DacState.RUN)
        self.assertTrue(dac.compare(self.frames[:200], bits=16))
        self.assertEqual(texts(dac).count("clocks stopped"), 1)
        self.assertEqual(sum(text.startswith("clocks locked") for text in texts(dac)), 2)

    def test_sample_rate_change_relocks(self):
        dac = Pcm5102a()
        t = I2sTransmitter(dac, 44100, pins=False).send(self.frames[:50], 0)
        I2sTransmitter(dac, 48000, pins=False).send(self.frames[50:100], t + 100)
        self.assertEqual(dac.sample_rate, 48000)
        self.assertIn("sample rate changed to 48000 Hz", texts(dac))
        self.assertIs(dac.state, DacState.RUN)

    def test_zero_data_auto_mute(self):
        dac = Pcm5102a()
        tx = I2sTransmitter(dac, 48000, pins=False)
        t = tx.send(self.frames[:200], 0)
        t = tx.send([(0, 0)] * 1500, t)
        self.assertTrue(dac.auto_muted)
        self.assertFalse(dac.output_enabled)
        tx.send(self.frames[:10], t)
        self.assertFalse(dac.auto_muted)
        self.assertEqual(texts(dac)[-2:], ["auto-mute: zero data", "auto-mute released"])


class WavFiles(unittest.TestCase):
    def test_received_stream_written_to_wav_matches_the_reference_file(self):
        frames = noise(500)
        reference = wav_bytes(44100, frames, 16)
        dac = Pcm5102a()
        source = read_wav(reference)
        I2sTransmitter(dac, source.sample_rate, data_bits=source.bits).send(source.frames, 0)
        buffer = io.BytesIO()
        dac.write_wav(buffer, bits=16)
        self.assertEqual(buffer.getvalue(), reference)            # the files are identical byte for byte

    def test_comparison_points_at_the_first_difference(self):
        frames = noise(100)
        dac = Pcm5102a()
        I2sTransmitter(dac, 44100, pins=False).send(frames, 0)
        damaged = list(frames)
        damaged[42] = (damaged[42][0] ^ 1, damaged[42][1])
        result = dac.compare(damaged, bits=16)
        self.assertEqual((bool(result), result.first_mismatch), (False, 42))
        self.assertFalse(dac.compare(frames + [(0, 0)], bits=16))

    def test_wav_without_clocks_is_refused(self):
        with self.assertRaises(RuntimeError):
            Pcm5102a().write_wav(io.BytesIO())


if __name__ == "__main__":
    unittest.main()
