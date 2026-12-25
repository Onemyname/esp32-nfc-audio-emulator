"""The real C++ of the example sketch, built for the host, on both chip models.

Skipped unless a C++ compiler is found (``pip install ziglang``) and three
environment variables say where the sources are, because neither the sketch
nor its libraries are part of this repository:

    EMU_SKETCH        path to evo_player.ino
    EMU_LIBDEPS       folder with Adafruit PN532, Adafruit BusIO, ESP32-audioI2S
    EMU_ARDUINO_CORE  framework-arduinoespressif32 folder
"""

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path

import context  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "native"))

import build  # noqa: E402

SOURCES = [os.environ.get(name) for name in ("EMU_SKETCH", "EMU_LIBDEPS", "EMU_ARDUINO_CORE")]
COMPILER = build.find_compiler()


@unittest.skipUnless(COMPILER, "no C++ compiler (pip install ziglang)")
@unittest.skipUnless(all(SOURCES), "EMU_SKETCH, EMU_LIBDEPS and EMU_ARDUINO_CORE are not set")
class RealSketch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import check_native
        sketch, libdeps, core = (Path(p) for p in SOURCES)
        library = build.build(sketch, libdeps, core, ROOT / "build" / "native", COMPILER)
        cls.runner = check_native.Runner(library, min(8, os.cpu_count() or 2), os.environ.get("EMU_REAL_FLAC"))

    def check(self, number):
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            getattr(self.runner, f"check_{number}")()
        self.assertTrue(self.runner.results[-1], log.getvalue())

    def test_1_start_up(self):
        self.check(1)

    def test_2_album_in_name_order(self):
        self.check(2)

    @unittest.skipUnless(os.environ.get("EMU_LONG"), "about a minute on eight cores; set EMU_LONG=1")
    def test_3_rotating_tag(self):
        self.check(3)

    def test_4_unknown_tag(self):
        self.check(4)

    def test_5_rf_field(self):
        self.check(5)

    def test_6_deep_sleep(self):
        self.check(6)

    def test_7_bit_exact_audio(self):
        self.check(7)

    def test_8_standing_platter(self):
        self.check(8)


if __name__ == "__main__":
    unittest.main()
